"""The checks of a commit as a consumer on the hub reads them from the mirror (ADR-2032 S4, rules E-93 and E-94).

`head_checks(connection, repository_id, owner, head_sha, now, enabled=...)` answers one `HeadChecks` in seven
statements, each by a primary key or an index: the projector's state (`POSITION`), the commit's check runs with the
workflow file of each run's check suite (`RUNS`) and, bounded apart, the displays of the hub's App (`DISPLAYS`), its
statuses (`STATUSES`), whether a reason that holds names the commit (`UNHELD`), its workflow runs, each at its
newest attempt (`WORKFLOW_RUNS`), and the rebuild state and the projector's position once more (`AGAIN`); each list
newest first.

Every read of the rows and reasons is the GitHub owner's `owner` (the binding of `agent_hub.ghmirror.store`, ADR-2032
S3b): the rows of that owner, the workflow runs of that owner beside its check runs, and the reasons of that owner, so
another owner's hook that sends facts or ties about the same IDs or the same commit changes nothing of the answer. A
reason without an owner (of a delivery that names none) still keeps the commit it names `unknown` for every owner
(`UNHELD`). The rows are what the hub's readers read of a head today: the check runs with their name, App, suite,
status and conclusion, the statuses with their context, state and the account that posted them, the workflow runs
with their file, check suite, status, conclusion and the pull requests they name.

**The state** (`state`) is the pull reader's own rollup (`agent_hub.pulls.derive.rollup`) over every status context
once at its newest status, and every check run but one a newer run of the same App and name supersedes in the same
workflow (`counted_runs`), the workflow being the file of the run's check suite (`gh_workflow_run.check_suite_id`).
Which App a run is of is asked in one place, `display.same_app`, of its ID and its slug: where one is missing or both
contradict each other the App is not known for certain, and such a run supersedes nothing and is superseded by nothing;
a display is only a run whose known parts all name the hub's App. The suite of a GitHub Actions run always belongs to a
workflow run, so a run that may be one (`ACTIONS`: by its ID, its slug, or neither known) whose workflow run the mirror
does not hold makes the state `unknown` (`unsettled`) until that workflow run is held. So does a run of any App whose
suite's held workflow runs name no readable file (`checks._workflow_run` keeps a missing, empty or too long `path` as
none) or different ones; a run of another App has no workflow, as the pull reader keeps it too. The hub's own statuses,
a context of `derive.HUB_STATUSES` posted by the hub's App (`_own`), are in the list of the statuses and never count
(ADR-2915). One that another or an unknown account posted counts beside them at its newest, but proves no check by
itself. A check run of the hub's App that only shows a run (`agent_hub.dfx_app.display`, ADR-3794) is in the list of
the runs, once per name at its newest, and never counts either: not in the state, the counts, the times or the reasons.
A run's result is its conclusion and none before it completed, a status's its state and none while `pending`. The state
is `success`, `failure` or `pending` only while the facts are current, and `unknown` with its `reasons` otherwise, the
lists then empty:

- `switch_off`: the switches `github_mirror` and `github_mirror_checks_model` are not both on (`enabled`, `enabled_in`);
- `not_projected`: S4's events were not projected over the whole stored range - the projector took a delivery with the
  switch off since its last replay from the first stored delivery (`gh_position.checks_since` is not 0); a rebuild of
  the mirror with the switch on (`agent-hub ghmirror rebuild`) covers the range again. The range counts only while the
  projector's last step ran with the switch on (`checks_through` is its position), so a delivery taken with the switch
  off makes it `not_projected` at once, before any further step; a projector that has taken no step yet (position 0
  with `checks_cleared`, `checks_since` still NULL) has nothing outside the range, so it counts as projected
  (`POSITION`); a rebuild's start sets `checks_cleared` false, so its position 0 counts so only after a clearing with
  the switch on emptied S4's tables;
- `rebuilding`: a rebuild of the mirror is requested, clears or replays (`agent_hub.ghmirror.rebuild`), before or
  after the rows are read, or one started while they were read (`AGAIN`);
- `moved`: the projector's position changed visibly between its two reads, so the rows may mix two states (`AGAIN`);
  a consumer reads again;
- `projector_behind`: a stored delivery waits for the projector longer than `LAG_SECONDS`;
- `not_held`: no check run and no counted status of that commit was delivered through the owner's hooks, or only
  statuses in the contexts of the hub's own;
- `unsettled`: a run or a counted status has an open reason (a tie, a refused time, a failed delivery), an
  open reason of a check run, a status or a workflow run names the commit (also one whose first delivery
  failed or was refused, so that the mirror holds no row of it), the record of a delivery whose object ID could
  not be read names it, or the workflow of a run that may be one of GitHub Actions is not known (above);
- `too_many`: the commit has more than `MAX_ROWS` runs, statuses or workflow runs; the displays are not among them,
  but for one whose name holds the prefix of the verdicts (`_SHOWN`).

Missing or outdated data never counts as green: a gate takes only `success`, and `unknown` blocks like `pending`
(E-93). `as_of` is GitHub's newest time among the runs and the counted statuses, None without one.

A failed delivery of S4's events whose payload names a readable commit (`head_sha` of a check run or workflow run,
`sha` of a status) and a readable repository ID keeps that commit `unknown`: its open reason does until a newer fact of
its object closes it, and where its object ID cannot be read its closed record (kind `delivery`) does for good.
What is not covered: a failed delivery whose body is no JSON object, or whose payload names no readable commit or no
readable repository ID, keeps its reason or record without a commit, counted as every failed delivery; it makes no
head `unknown`, so the one object it carried is missing from the head it belongs to until a newer fact of it arrives
or a read settles it (S6). KONZEPT part D lists this gap since the facts of a merge are built from `head_checks`
(E-93 point 9; `agent_hub.automerge.mirrored`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from agent_hub.dfx_app import display
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL
from agent_hub.pulls import derive

LAG_SECONDS = 10.0
"""How long a stored delivery may wait for the projector before the mirror is not current (plan section 5.1,
signal 2)."""
MAX_ROWS = 300
"""The runs, the statuses and the workflow runs of one commit read at most; a commit with more is `unknown`
(`too_many`). It also bounds the rollup, whose rule of the runs is linear in them (`counted_runs`)."""
UNKNOWN = "unknown"
_OPEN = (
    "EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = '{kind}' AND s.object_id = {alias}.id"
    " AND s.owner = {alias}.owner AND s.closed_at IS NULL)"
)
"""Whether a row has an open reason of its own owner, by the partial index `gh_sync_reason_open` (`kind`, `object_id`,
`owner`)."""
POSITION = (
    "SELECT p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL,"
    " CASE WHEN p.seq = 0 AND p.checks_cleared AND p.checks_since IS NULL THEN 0"
    " WHEN p.checks_through = p.seq THEN p.checks_since END,"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1),"
    " p.checks_rebuilds, p.seq FROM hub.gh_position p WHERE p.name = 'projector'"
)
AGAIN = (
    "SELECT replay_until IS NOT NULL OR clearing OR rebuild_requested_at IS NOT NULL, checks_rebuilds, seq"
    " FROM hub.gh_position WHERE name = 'projector'"
)
"""The rebuild state and the projector's position read once more after the rows. Under READ COMMITTED each statement
of `head_checks` reads a snapshot of its own, so the rows could mix the states before and after a projector step and
give a state no step ever had. A rebuild that started between `POSITION` and the rows - and cleared or replayed some of
them - shows as a rebuild requested, clearing or replaying, or, when it ended meanwhile, as one more started rebuild
(`checks_rebuilds`, counted by `rebuild.START`): the answer is then `unknown` with the reason `rebuilding`.
A change of the position (`seq`) visible between the two reads of it means a step of the projector committed in
between, which the last read sees under READ COMMITTED: the answer is then `unknown` with the reason `moved`.
A caller already in a REPEATABLE READ transaction reads all seven statements in one snapshot: a step committed meanwhile
is invisible, `seq` reads the same and the answer is of that one state, without detecting the later commit.
Only the projector's steps write the mirror's tables of S4 (`agent_hub.ghmirror.projector`, `.checkstore`,
`.rebuild`); on the projector's row of `gh_position` the operator's request of a rebuild (`rebuild.REQUEST`) only sets
the marker that `POSITION` and `AGAIN` read as `rebuilding`. The projector's steps alone also write
`gh_sync_reason`, which `RUNS`, `DISPLAYS`, `STATUSES` and `UNHELD` read: every statement that writes it is in
`agent_hub.ghmirror.store` (`OPEN`, `CLOSE`, `REPAIR`, `REPAIR_OWN`, `REPLAY_CLOSE`, `SUPERSEDE`, `RECORD`), called
through `store.apply`, `note_reason` and `record_reason` by a delivery's step of `agent_hub.ghmirror.projector` and
`.checkstore`, in the transaction that moves `seq`; a rebuild's start and clearing do not write it. Every step outside
a rebuild moves `seq` in the transaction that writes its rows. The start of a rebuild is `rebuild.START`, which sets
the rebuild state and raises `checks_rebuilds` in its own transaction; the clearing batches that follow it write
without moving `seq`, and `POSITION` or `AGAIN` shows them as `rebuilding`; the end of the clearing
(`rebuild.CLEARED`) moves `seq` back to 0, within the rebuild. So, under READ COMMITTED, the same `seq`, no rebuild
and the same rebuild count at both reads mean that no step of the projector committed between them and every read saw
the rows of one state.
`head_checks` opens no transaction of its own: it reads on the caller's connection, with the snapshot semantics of the
transaction the caller supplies, since a reader cannot in general change the isolation of a caller's established
transaction."""
_SHOWN = (
    "(((r.app_id = %s AND (r.app_slug IS NULL OR r.app_slug = %s)) OR (r.app_id IS NULL AND r.app_slug = %s))"
    f" AND (r.name = '{derive.LIGHT_STATUS}' OR strpos(lower(r.name), '{display.OWN_PREFIX}') = 0))"
)
"""The rows of the hub's App that are displays whatever stands before a verdict's prefix: a part of `display.shown`,
never more, only to bound the checks and the displays apart. It trims nothing, since a database and Python do not take
the same characters for a space: a name with the prefix anywhere but the exact one of the light checks is read with the
checks, where `head_checks` judges every row by `display.shown` itself. So a verdict is never cut off by the bound of
the displays, and an odd name of a display can only make the head `too_many`."""
_RUNS = (
    "SELECT r.id, r.app_id, r.app_slug, r.name, r.suite_id, r.status, r.conclusion, r.as_of, "
    + _OPEN.format(kind="check_run", alias="r")
    + ", (SELECT CASE WHEN count(*) = 0 THEN NULL WHEN min(w.workflow_file) = max(w.workflow_file)"
    " THEN min(w.workflow_file) ELSE '' END FROM hub.gh_workflow_run w WHERE w.repository_id = r.repository_id"
    " AND w.check_suite_id = r.suite_id AND w.owner = r.owner)"
    " FROM hub.gh_check_run r WHERE r.repository_id = %s AND r.head_sha = %s AND r.owner = %s"
    f" AND {_SHOWN} IS "
)
DISPLAYS = _RUNS + "TRUE ORDER BY r.id DESC LIMIT %s"
"""The displays of the hub's App on the commit (ADR-3794), read as `RUNS` reads the checks and bounded by themselves, so
no number of displays takes a check's place. Beyond `MAX_ROWS` the older ones are left out: a display decides
nothing."""
RUNS = _RUNS + "NOT TRUE ORDER BY r.id DESC LIMIT %s"
"""The commit's other runs of the owner, every check among them; the last column is the workflow file of the run's
suite in the workflow runs of the same owner, `''` where the held ones name no file or several and NULL when the mirror
holds no workflow run of the suite for that owner (`_workflow_missing`).
The mirror keeps a row per attempt of a workflow run (`gh_workflow_run`), so the suite of every attempt
is found, whether GitHub keeps the suite across a re-run's attempts or gives each attempt a new one; a suite belongs to
one commit and one workflow run, so the lookup reads the few entries of the suite in the index `gh_workflow_run_suite`
(`repository_id`, `check_suite_id`, `owner`, `id`, `attempt`); the runs are read by the index `gh_check_run_head`
(`repository_id`, `head_sha`, `owner`, `id`)."""
STATUSES = (
    "SELECT t.id, t.context, t.state, t.creator_login, t.as_of, "
    + _OPEN.format(kind="status", alias="t")
    + " FROM hub.gh_status t WHERE t.repository_id = %s AND t.sha = %s AND t.owner = %s ORDER BY t.id DESC LIMIT %s"
)
"""The commit's statuses of the owner, by the index `gh_status_sha` (`repository_id`, `sha`, `owner`, `id`)."""
UNHELD = (
    "SELECT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.repository_id = %s AND s.head_sha = %s"
    " AND s.head_sha IS NOT NULL AND (s.closed_at IS NULL OR s.kind = 'delivery')"
    " AND (s.owner = %s OR s.owner IS NULL))"
)
"""Whether a reason that names the commit (`gh_sync_reason.head_sha`, set only for S4's events) holds for the owner: an
open reason of a check run, a status or a workflow run, or the record of a delivery whose object ID could not be read
(kind `delivery`), which nothing closes and which holds for good - of the owner, or without an owner (a delivery that
names none), which holds for every owner. Another owner's reason never holds. The predicate is written as the partial
index `gh_sync_reason_head` writes it, so the read touches only the rows of that index for the commit, never the closed
reasons of other kinds."""
ACTIONS = (15368, "github-actions")
"""The App of GitHub Actions, whose check suites always belong to a workflow run (module docstring)."""
WORKFLOW_RUNS = (
    "SELECT DISTINCT ON (w.id) w.id, w.attempt, w.workflow_file, w.check_suite_id, w.status, w.conclusion,"
    " w.linked_numbers, w.created_at FROM hub.gh_workflow_run w WHERE w.repository_id = %s AND w.head_sha = %s"
    " AND w.owner = %s ORDER BY w.id DESC, w.attempt DESC LIMIT %s"
)
"""The commit's workflow runs of the owner, each at its newest attempt (one row per run, as GitHub's list of a commit's
runs), by the index `gh_workflow_run_head` (`repository_id`, `head_sha`, `owner`, `id`, `attempt`)."""
STATEMENTS = (POSITION, RUNS, DISPLAYS, STATUSES, UNHELD, WORKFLOW_RUNS, AGAIN)
"""`tests/platform/hub/ghmirror/test_checks_timing.py` times each."""


class Run(NamedTuple):
    """A check run of the commit."""

    id: int
    app_id: int | None
    app_slug: str | None
    name: str
    suite_id: int | None
    status: str
    conclusion: str | None


class Status(NamedTuple):
    """A commit status of the commit."""

    id: int
    context: str
    state: str
    creator_login: str | None


class WorkflowRun(NamedTuple):
    """A workflow run of the commit at its newest attempt."""

    id: int
    attempt: int
    workflow_file: str | None
    check_suite_id: int | None
    status: str
    conclusion: str | None
    linked_numbers: tuple[int, ...]
    """The numbers of the pull requests the run names."""
    created_at: datetime | None


@dataclass(frozen=True)
class HeadChecks:
    """The checks of one commit (module docstring); the lists newest first, all of them."""

    state: str
    """`success`, `failure`, `pending` or `unknown`."""
    as_of: datetime | None = None
    since: datetime | None = None
    """GitHub's oldest time among the runs, the counted statuses and the workflow runs."""
    counts: dict[str, int] = field(default_factory=dict)
    """The counted runs and statuses per result, as `hub.core_pull.ci_counts` names them; empty while `unknown`."""
    reasons: tuple[str, ...] = ()
    """Why the state is `unknown`; empty otherwise."""
    runs: tuple[Run, ...] = ()
    statuses: tuple[Status, ...] = ()
    workflow_runs: tuple[WorkflowRun, ...] = ()


def enabled_in(features: Any) -> bool:
    """Whether the switches of the mirror and of its checks are both on in a hub configuration's features."""
    return bool(features.enabled(GITHUB_MIRROR) and features.enabled(GITHUB_MIRROR_CHECKS_MODEL))


def run_params(repository_id: int, owner: str, sha: str) -> tuple[Any, ...]:
    """The parameters of `RUNS` and of `DISPLAYS`: at most `MAX_ROWS + 1` rows of each."""
    app_id, slug = display.app()
    return (repository_id, sha, owner, app_id, slug, slug, MAX_ROWS + 1)


def _workflow_missing(app: tuple[object, object], workflow_file: str | None) -> bool:
    """Whether the workflow the rule of the runs needs is not known: the run may be one of GitHub Actions and no
    workflow run of its suite is held, or, for whatever App, the ones held name no file or several."""
    return workflow_file == "" or (workflow_file is None and display.same_app(ACTIONS, app) is not False)


def _app_certain(app: tuple[object, object], workflow: str) -> bool:
    """Whether a run's App is known beyond doubt: its ID and its slug, and a workflow exactly where it is GitHub
    Actions."""
    return all(app) and display.same_app(ACTIONS, app) is bool(workflow)


def counted_runs(rows: Sequence[derive.CheckRow], apps: Sequence[tuple[object, object]]) -> list[str | None]:
    """The results of the check runs that count, in their order; `apps` holds the ID and the slug of the App of each.

    A run is superseded only by a run with a higher ID of the same name, the same workflow and beyond doubt the same
    App: both name its ID and its slug, and `display.same_app` says so. A name says nothing across Apps, so a newer run
    of one never hides the failure of another, and a run whose App is not known for certain neither supersedes nor is
    superseded: one that misses its ID or slug, or one whose workflow contradicts them, since the runs of GitHub Actions
    have a workflow and those of every other App none.

    Each run is compared with the newest run of each App under its name and workflow, not with every run; the pull
    reader's rule (`derive.counted_results`) differs, since its rows keep no App (ADR-2032, amendment of 2026-12-30)."""
    newest: dict[tuple[str, str], dict[tuple[object, object], int]] = {}
    keyed = [((row.name, row.workflow), app, row) for app, row in zip(apps, rows, strict=True)]
    for key, app, row in keyed:
        if _app_certain(app, row.workflow):
            of = newest.setdefault(key, {})
            of[app] = max(of.get(app, 0), row.github_id)
    return [
        row.conclusion
        for key, app, row in keyed
        if not _app_certain(app, row.workflow)
        or not any(
            github_id > row.github_id and display.same_app(app, other) is True
            for other, github_id in newest[key].items()
        )
    ]


def _own(context: str, creator_login: object) -> bool:
    """Whether a commit status is the hub's own word about the head (`derive.HUB_STATUSES`) and so no check of it: only
    one the hub's App posted. One of another account, or of an unknown one, counts like any other status."""
    return not derive.counts_as_check("status", context) and creator_login == f"{display.app()[1]}[bot]"


def head_checks(
    connection: Any, repository_id: int, owner: str, head_sha: str, now: datetime, *, enabled: bool
) -> HeadChecks:
    """The checks of the commit `head_sha` of GitHub's repository `repository_id` at `now` as the rows and reasons of
    the GitHub owner `owner` hold them (module docstring)."""
    sha, login, limit = head_sha.lower(), owner.lower(), MAX_ROWS + 1
    position = connection.execute(POSITION).fetchone()
    assert position is not None  # the projector's row is seeded by the migration
    rebuilding, since, waiting, rebuilds, seq = position
    checks = connection.execute(RUNS, run_params(repository_id, login, sha)).fetchall()
    displays = connection.execute(DISPLAYS, run_params(repository_id, login, sha)).fetchall()[:MAX_ROWS]
    statuses = connection.execute(STATUSES, (repository_id, sha, login, limit)).fetchall()
    unheld = connection.execute(UNHELD, (repository_id, sha, login)).fetchone()[0]
    flows = connection.execute(WORKFLOW_RUNS, (repository_id, sha, login, limit)).fetchall()
    again = connection.execute(AGAIN).fetchone()
    assert again is not None
    still_rebuilding, rebuilds_after, seq_after = again
    rebuilding = bool(rebuilding or still_rebuilding or rebuilds_after != rebuilds)  # `AGAIN`
    moved = seq_after != seq  # the position changed visibly between the reads (`AGAIN`)
    held = sorted([*checks, *displays], key=lambda row: -int(row[0]))
    listed: dict[str, int] = {}
    for row in held:  # newest first: the displays of the hub's App, each name at its newest
        if display.shown(*row[1:4]):
            listed.setdefault(row[3], row[0])
    runs = [row for row in held if not display.shown(*row[1:4])]
    newest_statuses: dict[tuple[str, bool], Any] = {}
    for row in statuses:  # newest first: the first status of a context is its newest (the highest ID)
        # the hub's own word never takes the place of what another account posted in the same context
        newest_statuses.setdefault((row[1], _own(row[1], row[3])), row)
    counted = [row for (_context, own), row in newest_statuses.items() if not own]
    # a status in a context of the hub's own proves no check, whoever posted it
    proven = bool(runs) or any(derive.counts_as_check("status", row[1]) for row in counted)
    flow_missing = any(_workflow_missing((row[1], row[2]), row[9]) for row in runs)
    times = [row[7] for row in runs] + [row[4] for row in counted]
    unsettled = unheld or flow_missing or any(row[8] for row in runs) or any(row[5] for row in newest_statuses.values())
    reasons = [
        reason
        for reason, holds in (
            ("switch_off", not enabled),
            ("not_projected", since != 0),
            ("rebuilding", bool(rebuilding)),
            ("moved", moved),
            ("projector_behind", waiting is not None and now - waiting > timedelta(seconds=LAG_SECONDS)),
            ("not_held", not proven),
            ("unsettled", bool(unsettled)),
            ("too_many", max(len(checks), len(runs), len(statuses), len(flows)) > MAX_ROWS),
        )
        if holds
    ]
    as_of = max(times) if times else None
    if reasons:  # decided before the rollup, which a commit read whole and current only needs
        return HeadChecks(UNKNOWN, as_of, reasons=tuple(reasons))
    # Only a check run supersedes a check run (`counted_runs`); a status counts once per context at its newest, as read
    # above. A commit with a run or a status that proves a check (no `not_held`) has a result: `success`, `failure` or
    # `pending`.
    results = counted_runs(
        [
            derive.CheckRow(
                "check_run", row[9] or "", str(row[3]), int(row[0]), row[6] if row[5] == "completed" else None
            )
            for row in runs
        ],
        [(row[1], row[2]) for row in runs],
    )
    results += [None if row[2] == "pending" else row[2] for row in counted]
    state, counts = derive.rollup(results)
    return HeadChecks(
        state,
        as_of,
        min([*times, *(row[7] for row in flows if row[7] is not None)]),
        counts,
        (),
        tuple(Run(*row[:7]) for row in held if listed.get(row[3]) == row[0] or not display.shown(*row[1:4])),
        tuple(Status(*row[:4]) for row in statuses),
        tuple(_workflow_run(row) for row in flows),
    )


def rerunning(found: HeadChecks) -> bool:
    """Whether a workflow run of the commit is under way whose check runs the rows may not show yet, so an old green
    result may stand for a check that runs again: a repeated attempt that has not completed - its later jobs get their
    check runs one by one, and until then the ones of the attempt before are the newest - or a run not completed of
    whose suite no unfinished check run is held. Both witnesses follow the same deliveries, so neither shows it."""
    unfinished = {run.suite_id for run in found.runs if run.status != "completed"}
    return any(
        flow.status != "completed" and (flow.attempt > 1 or flow.check_suite_id not in unfinished)
        for flow in found.workflow_runs
    )


def _workflow_run(row: Sequence[Any]) -> WorkflowRun:
    """A row of `WORKFLOW_RUNS` as a `WorkflowRun`, each field named. The row is still read by position: a row of
    another number of columns fails here, and `test_a_consumer_reads_the_checks_of_a_head` holds the order of the
    statement's columns against the fields."""
    run_id, attempt, workflow_file, check_suite_id, status, conclusion, linked_numbers, created_at = row
    return WorkflowRun(
        id=run_id,
        attempt=attempt,
        workflow_file=workflow_file,
        check_suite_id=check_suite_id,
        status=status,
        conclusion=conclusion,
        linked_numbers=tuple(linked_numbers),
        created_at=created_at,
    )
