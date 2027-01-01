"""The job of the parity comparison (ADR-1661 section 6 step 3): `prflow.parity` reads what the hub kept, compares it
(`parity`) and records the result in the audit (`pr.parity`).

Every `INTERVAL_SECONDS` while the switch `hub_pr_orchestration` is on, a pass compares for each listed, coordinated
core repository its next UTC day that ended at least `SETTLE` ago, so what follows an intent had time to happen: the day
after the last one it recorded, at most `BACK` days back, else the newest such day. A repository's day is recorded once
for each number of the rules (`RULES`): a pass without a new day compares the newest of those `BACK` days again whose
newest result has an older number, or none. What came after the first comparison never takes a difference away then
(`parity.judge_again`). The earlier rows stay, so whoever reads a day takes its newest `compared` and the rows right
before it.
Before the first comparison of a repository the pass records its day (`begun`), so a day that fails is still the next
one, also when it is the first.

Each pull request that was open at any time of the day, or of which something happened on it after its end (`ENDED`), is
read and judged in a transaction of its own, outside every
request, each statement by an index and at most a page of rows (ADR-1191). It reads the hub's own tables alone and
writes nothing but its audit rows: nothing on GitHub, no intent, no decision. A pull request with more rows than a
statement reads (`TooMany`) is counted as `unread` and never judged on a part of its rows. Any other error records
no result of the repository's day but that it failed (`failed`): the day stays due and a later pass compares it whole,
up to `BACK` days back.

The result of a repository's day is one transaction of audit rows in the default workgroup of the repository's
organization, whose readers are members of it that read the same intents (`GET /v1/orgs/{org}/pr-intents`).
So a session of that workgroup reads it with `list_audit` and the action `pr.parity`, without a route or a table of its
own. The target is the repository's row; the detail names the repository (a private one by its alias, where it has one):

- `begun`: the first day of the repository, recorded before it is compared;
- `counted`: the cases of a kind, result and cause; of an unexplained one also how many of them have no row of their own
  (`unlisted`);
- `difference`: one unexplained case with its number, head, kind, cause and time, at most `LISTED`, of which every kind
  and cause has a fair share (`_listed`); of a write that was lost also the code it ended with (`outcome`);
- `unread`: a pull request that was not judged, at most `LISTED`;
- `failed`, a transaction of its own with the audit result `failed`: the comparison of the day ended with an error,
  named by its class; once until the repository has another row, however often it fails. It is no result of the day;
- `compared`, always the last row: the day's totals. `no_data` says that no case was compared, which is no parity, and
  `unlisted` how many unexplained cases and unread pull requests have no row of their own; `rules` is the number of the
  rules it was compared by, `led_seconds` how much of the day the hub is proven to have led the workgroup the row
  stands in (`parity_led`); the coordinator of a task is judged by when the hub led that task's own workgroup.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, NamedTuple, cast
from uuid import UUID

from agent_hub import repo_names
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audits
from agent_hub.coordinator import light
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL, HUB_PR_ORCHESTRATION
from agent_hub.ghmirror import ci
from agent_hub.ghmirror import runs as mirror_runs
from agent_hub.jobs import Job

from . import dispatch, measured, parity, parity_led, parity_waits, routes
from . import runs as own_runs

LOG = logging.getLogger("agent_hub.prflow")
ACTION = "pr.parity"
BEGUN = "begun"
COMPARED = "compared"
FAILED = "failed"
RULES = 7
"""The number of the rules a day is compared by, higher with every change that can change a result: a day of the last
`BACK` days with a lower number, or none, is compared again."""
INTERVAL_SECONDS = 900.0
SETTLE = timedelta(hours=6)
"""How long after a day its comparison waits, so what follows its last intents had time to happen."""
BACK = 7
"""The most days a pass goes back for a day it missed."""
LISTED = 300
"""The most unexplained cases, and the most unread pull requests, one day of a repository lists: more than its worst
day so far had (183). The rows of a day are one statement under the lock of the audit's chain, for which every other
writer of the audit waits, so there is a bound (ADR-1191); what it leaves out is counted (`unlisted`)."""
MOST = 2**63 - 1
"""The highest position of the audit."""
PAGE = 500
"""The pull requests one statement reads."""
ROWS = 2_000
"""The rows one statement reads of a pull request."""
LATE = timedelta(days=1)
"""How long after its end the light runs of a pull request still end: a run that waits is given up after a day."""
JOB_ROWS = 1_000
"""The rows of the coordinator one statement reads of a task."""
BEFORE_PAGES = 5
"""The statements that look before the time in question for the row that stood when it began."""
HEADS = 100
"""The heads whose runs one statement reads."""
PLACES = 200
"""The other pull requests of a task whose heads one statement reads (`HOLDERS`)."""
RESULTS = 1_000
"""The rows of earlier results one statement reads."""

REPOS = (
    "SELECT r.id, r.org_id, r.full_name, CASE WHEN r.private IS NOT FALSE THEN coalesce(r.alias, r.full_name)"
    " ELSE r.full_name END, (SELECT w.id FROM hub.wg w WHERE w.org_id = r.org_id AND w.is_default)"
    " FROM hub.core_repo r WHERE r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL ORDER BY r.id"
)
EARLIER = (
    "SELECT a.seq, a.at, a.detail ->> 'day', a.detail ->> 'event', (a.detail ->> 'rules')::integer FROM hub.audit a"
    " WHERE a.org_id = %s AND a.target_id = %s AND a.action = 'pr.parity' AND (- a.seq) > %s AND (- a.seq) < %s"
    " ORDER BY (- a.seq) LIMIT %s"
)
"""A page of the repository's rows between two positions, the newest first, by the index
`audit_org_target_action_newest`."""
OPEN = (
    "SELECT p.number FROM hub.core_pull p WHERE p.repo_id = %s AND p.state = 'open' AND p.number > %s"
    " AND p.created_at < %s ORDER BY p.number LIMIT %s"
)
ENDED = (
    "SELECT p.closed_at, p.number, p.closed_at >= %s OR EXISTS (SELECT 1 FROM hub.core_review v"
    " WHERE v.repo_id = p.repo_id AND v.number = p.number AND v.at >= %s) OR EXISTS (SELECT 1"
    " FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number AND i.recorded_at >= %s)"
    " OR coalesce((SELECT b.at FROM hub.audit b WHERE b.org_id = p.org_id AND b.target_id = p.responsible_task::text"
    "   AND b.action = 'task.mode_driver' ORDER BY (- b.seq) LIMIT 1) >= %s, false)"
    " FROM hub.core_pull p WHERE p.state <> 'open' AND (p.closed_at, p.repo_id, p.number) > (%s, %s, %s)"
    " AND p.repo_id = %s AND p.created_at < %s ORDER BY p.closed_at, p.repo_id, p.number LIMIT %s"
)
"""The pull requests that ended after a position, by the index `core_pull_ended`, each with whether the day can have a
case of it: it ended after the first of the times (`LATE` before the day), or it has a review, an intent or a row of its
task's coordinator since the day began, each by an index. A Review 2 may follow a merge by days (ADR-1153)."""
PULL = (
    "SELECT p.head_sha, p.id, p.base, p.head, r.alias, (SELECT (f.facts ->> 'fork')::boolean"
    " FROM hub.core_pull_facts f WHERE f.repo_id = p.repo_id AND f.number = p.number),"
    f" {measured.IS_ONE}, ARRAY(SELECT w.ended_at FROM hub.pull_person_wait w WHERE w.pull_id = p.id"
    " AND w.ended_at IS NOT NULL), (SELECT CASE WHEN bool_and(e.state <> 'open') THEN max(e.closed_at) END"
    " FROM hub.core_pull_facts f"
    " CROSS JOIN LATERAL jsonb_array_elements_text(CASE WHEN jsonb_typeof(f.facts -> 'after_pulls') = 'array'"
    " THEN f.facts -> 'after_pulls' ELSE '[]'::jsonb END) n"
    " JOIN hub.core_pull e ON e.repo_id = p.repo_id AND e.number = n::integer"
    " WHERE f.repo_id = p.repo_id AND f.number = p.number), p.updated_at, p.merged_at"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE p.repo_id = %s AND p.number = %s"
)
"""The pull request with what the planner decides its route by (`routes.classify`), whether its head holds the results
of a measuring run, and when each of its two holds ended: its waits for a person (`agent_hub.personwaits`), and the last
of the earlier pull requests its text names (`agent_hub.automerge.holds`), null while one of them is open; and
GitHub's times of its last change and of its merge, whose change in `CHANGES` has the time the hub saw it. The facts
are those of the newest head they were built for; a pull request never changes its fork."""
INTENTS = (
    "SELECT i.kind, i.head_sha, i.recorded_at, i.mode, i.detail, CASE WHEN i.mode = 'shadow' THEN NULL ELSE"
    " ARRAY(SELECT x.outcome FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key) END,"
    " CASE WHEN i.mode <> 'shadow' THEN (SELECT min(x.ran_at) FROM hub.core_pull_intent_run x"
    "   WHERE x.org_id = i.org_id AND x.key = i.key AND x.outcome = 'claimed') END"
    " FROM (SELECT n.* FROM hub.core_pull_intent n WHERE n.repo_id = %s AND n.number = %s AND n.kind <> 'status'"
    "   LIMIT %s) i ORDER BY i.recorded_at, i.id"
)
"""The intents of a pull request but its statuses, by the index of the repository, number and head, each with the
outcomes of its run and when the hub claimed it."""
STATUSES = (
    "SELECT n.head_sha, n.recorded_at, n.detail ->> 'description' FROM hub.core_pull_intent n"
    " WHERE n.repo_id = %s AND n.number = %s AND n.kind = 'status' AND n.head_sha = ANY(%s) LIMIT %s"
)
"""The recorded statuses of the heads the day can judge (`touched`), by the index of the repository, number and head:
what the planner saw of each and since when (`parity._views`). A status stands until the next one of its head, so a time
alone would leave out the one that stood then; the heads a long-lived pull request left before the day bring none."""
CHANGES = (
    "SELECT c.kind, c.at, c.from_value, c.to_value FROM hub.core_pull_change c WHERE c.repo_id = %s AND c.number = %s"
    " AND c.kind IN ('head', 'draft', 'mergeable', 'closed', 'merged', 'reopened') ORDER BY c.at, c.id LIMIT %s"
)
REVIEWS = (
    "SELECT v.run, v.head_sha, v.at, v.result, x.carried_from IS NOT NULL FROM hub.core_review v"
    " LEFT JOIN hub.pull_record x ON x.id = v.record_id WHERE v.repo_id = %s AND v.number = %s AND v.run IS NOT NULL"
    " AND v.head_sha IS NOT NULL ORDER BY v.at LIMIT %s"
)
"""The reviews of a pull request, each with whether its record was carried over from an earlier head (ADR-2930)."""
TASKS = (
    "SELECT k.id, k.org_id, k.wg_id FROM hub.task k WHERE k.id IN (SELECT t.task_id FROM hub.core_pull_task t"
    " WHERE t.repo_id = %s AND t.number = %s UNION ALL SELECT p.responsible_task FROM hub.core_pull p"
    " WHERE p.repo_id = %s AND p.number = %s) LIMIT %s"
)
"""The tasks linked to the pull request and its responsible one, each with its workgroup, whose setting says whether the
hub leads it (`parity_led`)."""
JOBS = (
    "SELECT a.seq, a.at, a.detail ->> 'mode', a.detail ->> 'step', a.detail ->> 'reason', a.detail ->> 'job',"
    " a.detail ->> 'head', (a.detail ->> 'number')::integer FROM hub.task t CROSS JOIN LATERAL"
    " (SELECT b.seq, b.at, b.detail FROM hub.audit b WHERE b.org_id = t.org_id AND b.target_id = t.id::text"
    "   AND b.action = 'task.mode_driver' AND (- b.seq) > %s ORDER BY (- b.seq) LIMIT %s) a WHERE t.id = %s"
)
"""The rows of the coordinator of a task before a position, the newest first, by the index
`audit_org_target_action_newest`: page by page back to the time in question, however many there are."""
STOPS = (
    "SELECT x.at FROM hub.task_transition x WHERE x.task_id = %s AND x.state = 'closed' UNION ALL SELECT a.at"
    " FROM hub.task t CROSS JOIN LATERAL (SELECT b.at, b.detail FROM hub.audit b WHERE b.org_id = t.org_id"
    "   AND b.target_id = t.id::text AND b.action = 'task.mode_off' ORDER BY (- b.seq) LIMIT %s) a"
    " WHERE t.id = %s AND a.detail ->> 'mode' = 'coordinator'"
)
"""When the task was closed, by the key of its transitions, and when its mode was switched off, by the index above."""
LINKS = (
    "SELECT ct.number, min(ct.at), ct.repo_id, (SELECT min(ot.at) FROM hub.core_pull_task ot"
    "   WHERE ot.repo_id = ct.repo_id AND ot.number = ct.number AND ot.task_id <> ct.task_id"
    "   AND (ot.role = 'created' OR ot.source = 'title') AND EXISTS (SELECT 1 FROM hub.task_mode om"
    f"   WHERE om.task_id = ot.task_id AND om.mode = '{coordinator.MODE}'))"
    " FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id WHERE ct.task_id = %s AND "
    + coordinator._TASK_LINK
    + " GROUP BY ct.repo_id, ct.number, ct.task_id ORDER BY min(ct.at) LIMIT %s"
)
"""The pull requests of the task by the links the coordinator drives one by (`coordinator.store._TASK_LINK`), by the
index `core_pull_task_task`: each with the time of its first link, its repository, and the first such link of another
task that ever had the mode, by the index `core_pull_task_pull`. Until then the task drove it alone; from
then on `coordinator.store.SOLE` chose one of them by what no row keeps (the responsible task, the mode, a hand-back, a
closed task as they were then), so nobody takes today's answer for that time."""
NEWEST_HEADS = (
    "SELECT p.number, p.head_sha, CASE WHEN p.state <> 'open' THEN p.closed_at END,"
    " (SELECT max(c.at) FROM hub.core_pull_change c WHERE c.repo_id = p.repo_id AND c.number = p.number"
    "   AND c.kind = 'reopened') FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = ANY(%s::integer[]) LIMIT %s"
)
"""The head each of the pull requests of the task has now, when it was closed or merged, where it is, and when it was
reopened last, by the key of the repository and number and one probe of the index `core_pull_change_cycle` each: a
row of the coordinator that tells of a close without a number is of one that was closed by then
(`parity_waits._Whose`)."""
HOLDERS = (
    "SELECT c.number, c.at, c.id, c.from_value, c.to_value"
    " FROM unnest(%s::integer[], %s::timestamptz[], %s::uuid[]) n (number, at, id) CROSS JOIN LATERAL"
    " (SELECT k.number, k.at, k.id, k.from_value, k.to_value FROM hub.core_pull_change k WHERE k.repo_id = %s"
    " AND k.number = n.number AND k.kind = 'head' AND (k.at, k.id) > (n.at, n.id) ORDER BY k.at, k.id LIMIT %s) c"
    " LIMIT %s"
)
"""A page of the changes of the head of the pull requests of the task, for each those after a position of its own, by
the index `core_pull_change_head`: a row of the coordinator without a number names a head alone, and only one of those
that had it then can be meant (`parity_waits._Whose`). Read for each repository in which the task has one, since no row
names the repository. No condition stands behind the index, so a page never reads more changes than it returns, whether
one of them is of a head in question or not (`_beside`)."""
MOVES = 10 * ROWS
"""The most changes of the head the comparison reads of the pull requests of a task."""
FIXES = (
    "SELECT f.head_sha, f.ordered_at FROM hub.pr_fix f WHERE f.pull_id = %s AND f.text IS NOT NULL"
    " ORDER BY f.ordered_at LIMIT %s"
)
"""The auto-fix orders of conflicts of the pull request (ADR-1088), by the index `pr_fix_pull`. Only an order has the
instruction the hub built (`text`), whatever became of it; an occasion blocked from the start has none."""
MIRRORED = (
    "SELECT p.merged_by, e.action, e.at, e.actor_login, p.head_ref, p.head_repository_id FROM hub.gh_pull p"
    " LEFT JOIN hub.gh_pull_event e"
    " ON e.pull_id = p.id AND e.owner = p.owner AND e.action IN ('converted_to_draft', 'ready_for_review')"
    " AND e.source = 'delivery' WHERE p.repository_id = %s AND p.number = %s AND p.owner = %s LIMIT %s"
)
"""Who merged the pull request and who moved it into draft and out of it, as GitHub's deliveries name them, and the
branch it comes from."""
RUNS = (
    "SELECT w.head_sha, w.id, w.attempt, w.workflow_file, w.status, w.conclusion, w.event = 'workflow_dispatch',"
    " w.created_at, w.as_of, w.linked_numbers, w.event, w.head_branch, w.head_repository_id, w.written_at"
    " FROM hub.gh_workflow_run w WHERE w.repository_id = %s"
    " AND w.head_sha = ANY(%s) AND w.owner = %s AND w.workflow_file = ANY(%s) LIMIT %s"
)
"""Every attempt of the light workflows' runs of the heads, by the index `gh_workflow_run_head`."""
UNSETTLED = (
    "SELECT h.sha FROM unnest(%s::text[]) h (sha) WHERE ("
    + ci.UNHELD.replace("s.head_sha = %s", "s.head_sha = h.sha")
    + ") LIMIT %s"
)
"""The heads whose runs the mirror does not prove, by its own condition for a repository, a head and an owner
(`ghmirror.ci.UNHELD`): an open reason names the commit, or a delivery whose object nobody could read. Such a run may
have ended although its row says that it goes. By the index `gh_sync_reason_head`, once for each head."""
OTHERS = (
    "SELECT o.head_ref, o.head_repository_id, o.head_sha, o.created_at, o.closed_at FROM hub.gh_pull o"
    " WHERE o.repository_id = %s AND o.head_sha = ANY(%s) AND o.owner = %s AND o.number <> %s LIMIT %s"
)
"""The other pull requests whose newest head is one of the heads, by the index `gh_pull_head_sha`: one open pull request
of the same branch has the same head, and one that ended kept its last one."""
MERGED = (
    "SELECT m.origin, m.head_sha FROM hub.merge_request m WHERE m.org_id = %s AND m.repo = %s AND m.number = %s"
    " AND m.state = 'merged' LIMIT %s"
)
STATEMENTS = (
    REPOS, EARLIER, OPEN, ENDED, PULL, INTENTS, STATUSES, CHANGES, REVIEWS, TASKS, JOBS, STOPS, LINKS, NEWEST_HEADS,
    HOLDERS, FIXES, MIRRORED, UNSETTLED, RUNS, OTHERS, MERGED, *parity_led.STATEMENTS,
)  # fmt: skip
"""Every statement of the comparison; `tests/platform/hub/prflow/test_parity_timing.py` times each."""


class Repo(NamedTuple):
    id: UUID
    org_id: UUID
    full_name: str
    shown: str
    """The name the result carries (module docstring)."""
    wg_id: UUID | None


class TooMany(Exception):
    """A pull request has more rows than a statement reads: it is not judged on a part of them."""


def _all(connection: Any, statement: str, params: Sequence[Any], most: int = ROWS) -> list[Any]:
    rows = connection.execute(statement, (*params, most + 1)).fetchall()
    if len(rows) > most:
        raise TooMany
    return cast(list[Any], rows)


def pulls(connection: Any, repo: Repo, since: datetime, until: datetime) -> tuple[list[int], frozenset[int]]:
    """The numbers of the pull requests of the repository that can have a case in `[since, until)`, and which of them
    had ended before it."""
    found: set[int] = set()
    ended: set[int] = set()
    number = 0
    while True:
        rows = connection.execute(OPEN, (repo.id, number, until, PAGE)).fetchall()
        found.update(int(row[0]) for row in rows)
        if len(rows) < PAGE:
            break
        number = int(rows[-1][0])
    at, number = parity.EVER, 0
    while True:
        params = (since - LATE, since, since, since, at, repo.id, number, repo.id, until, PAGE)
        rows = connection.execute(ENDED, params).fetchall()
        found.update(int(row[1]) for row in rows if row[2])
        ended.update(int(row[1]) for row in rows if row[2] and row[0] < since)
        if len(rows) < PAGE:
            return sorted(found), frozenset(ended)
        at, number = rows[-1][0], int(rows[-1][1])


def _light_files(connection: Any, repo: Repo, number: int) -> list[str]:
    """The paths of the repository's light workflows as the start of the light checks takes them (`dispatch`)."""
    if light.platform_runs(repo.full_name):
        return []
    names = light.workflows_of(repo.full_name) or dispatch.trusted_in(connection, repo.id, number)[1]
    return [f".github/workflows/{name}" for name in names]


def _mirror(connection: Any, repo: Repo, now: datetime, enabled: bool) -> tuple[int, str] | None:
    """The mirror's ID and owner of the repository; None while its rows do not say the day: it is off or rebuilt, does
    not hold the stored deliveries, has one waiting for longer than an hour, or does not know the repository."""
    if not enabled:
        return None
    position = connection.execute(ci.POSITION).fetchone()
    if position is None or position[0] or position[1] != 0:
        return None
    if position[2] is not None and now - position[2] > timedelta(hours=1):
        return None
    name = repo.full_name.lower()
    owner = name.split("/", 1)[0]
    found = connection.execute(mirror_runs.REPOSITORY, (name, owner)).fetchone()
    return None if found is None or found[1] else (int(found[0]), owner)


Rule = Callable[[mirror_runs.PullRuns, mirror_runs.Run, int], bool]
"""Whether a write of the hub may name a run of the pull request of that number (`runs.own`, `runs.cancellable`)."""


def _named(
    rule: Rule,
    pull: tuple[int, Sequence[Any] | None],
    others: Sequence[Any],
    row: Sequence[Any],
    intent: parity.Intent | None = None,
) -> bool | None:
    """What the writer's own `rule` says of the run in `row` (`RUNS`) of the `pull` request: its number and the name and
    repository of its branch. The mirror keeps of the `others` when each was made and when it last ended, never whether
    it was open in between, and may lack a branch: where the answer depends on that, it is None. `intent`: the write
    that may name it, however long after the run: only the others there from when it was sent until it expired count for
    it. Without one, those there while the run went do."""
    number, branch = pull
    sha, ident, attempt, file, status, conclusion, _, created, ended, linked, event, name, repository = row[:13]
    since, until = (created, ended) if intent is None else (intent.sent - parity.CLOCKS, intent.expires)
    there = [o for o in others if (o[3] is None or o[3] <= until) and (None in (since, o[4]) or o[4] >= since)]
    shared = any(branch is not None and tuple(o[:2]) == tuple(branch) for o in there)
    beside = shared or any(o[2] == sha for o in there)
    refs: list[Any] = [branch]
    if branch is None or None in (name, repository):
        name, repository, refs = "?", 0, [("?", 0), ("", None)]
    run = mirror_runs.Run(
        ident, attempt, file, status, conclusion, tuple(linked), created, event, name, repository, None, None
    )
    said = {
        rule(mirror_runs.PullRuns(0, "open", ref, sha, home, "", None, None, None, *open_, False, ()), run, number)
        for ref, home in refs
        for open_ in ((False, False), (shared, beside))
    }
    return said.pop() if len(said) == 1 else None


def _runs(
    connection: Any,
    mirror: tuple[int, str],
    pull: tuple[int, Sequence[Any] | None],
    heads: Sequence[str],
    files: list[str],
    *,
    intents: Iterable[parity.Intent],
) -> dict[str, Any]:
    """The light runs of the heads but those that name other pull requests alone, each with what each re-run and cancel
    among the `intents` may do with it at its own time; the heads of those left out, and those whose runs are not proven
    (`parity.History`: `runs`, `elsewhere`, `unsettled`)."""
    rules = {"ci_rerun": own_runs.own, "ci_cancel": own_runs.cancellable}
    asked = [intent for intent in intents if intent.kind in rules]
    rows: list[Any] = []
    others: list[Any] = []
    unsettled: set[str] = set()
    for start in range(0, len(heads), HEADS):
        part = list(heads[start : start + HEADS])
        # before the runs: a reason that is closed by now was closed by a delivery whose state they show
        unsettled |= {row[0] for row in _all(connection, UNSETTLED, (part, mirror[0], mirror[1]))}
        rows += _all(connection, RUNS, (mirror[0], part, mirror[1], files))
        others += _all(connection, OTHERS, (mirror[0], part, mirror[1], pull[0]))
    runs = tuple(
        replace(
            parity.Run(*row[:9]),
            written=row[13],
            named=tuple(
                # a cancel leaves a run whose event the mirror does not know alone
                (intent.kind, intent.sent, None)
                if intent.kind == "ci_cancel" and row[10] is None
                else (intent.kind, intent.sent, _named(rules[intent.kind], pull, others, row, intent))
                for intent in asked
                if intent.head == row[0]
            ),
        )
        for row in rows
        if not row[9] or pull[0] in row[9]
    )
    elsewhere = frozenset(row[0] for row in rows if row[9] and pull[0] not in row[9])
    return {"runs": runs, "elsewhere": elsewhere, "unsettled": frozenset(unsettled)}


def touched(history: parity.History, since: datetime) -> list[str]:
    """The heads a case from `since` on can name or be judged by: those the pull request had since then, those of
    each row since then, and the one that followed the head of each run that ended since then."""
    moves = [change for change in history.changes if change.kind == "head" and change.at >= since]
    heads = {history.head, parity.head_at(history, since)}
    heads |= {value for move in moves for value in (move.old, move.new) if value is not None}
    heads |= {intent.head for intent in history.intents if intent.sent >= since}
    heads |= {review.head for review in history.reviews if review.at >= since}
    given = (*history.jobs, *(job for drive in history.drives for job in drive.unclear))
    heads |= {head for _, head, at in given if at >= since}
    ended = [run for run in history.runs or () if run.ended >= since]
    heads |= {run.head for run in ended}
    heads |= {head for run in ended if (head := parity.followed(history, run)) is not None}
    return sorted(heads)


def _judged_from(history: parity.History, since: datetime) -> datetime:
    """Since when the rows of the coordinator decide a case from `since` on: the begin of the first stay at one of the
    heads such a case can name (`touched`), since the orders of a head are judged over all of its stays."""
    begins = [stay.since for head in touched(history, since) for stay in parity._stays(history, head)]
    return min(begins, default=since)


def _driven(
    connection: Any,
    pull: tuple[UUID, int],
    task: UUID,
    heads: Collection[str],
    since: datetime,
    *,
    led: parity_waits.Led,
) -> parity_waits.Drive:
    """What the coordinator of the task did with the pull request from `since` on, and the jobs it gave for it then;
    `led`: when the hub led the task's workgroup.
    The rows are read page by page back to `since`, and at most `BEFORE_PAGES` further for the one that stood then;
    before its link to the task there is none."""
    links = _all(connection, LINKS, (task,))
    linked = min((link[1] for link in links if (link[2], link[0]) == pull), default=None)
    if linked is None:
        return parity_waits.Drive()
    # of the only one every row is that names no other number
    beside, times, closes = _beside(connection, pull, links if len(links) > 1 else ())
    newest = [
        parity_waits.Link(
            int(number), at, rival, *closes.get((repo, int(number)), (None, None)), own=(repo, number) == pull
        )
        for number, at, repo, rival in links
    ]
    begin = max(since, linked) - parity_waits.PASS
    stops = [parity_waits.Row(row[0], parity_waits.OFF) for row in connection.execute(STOPS, (task, ROWS, task))]
    rows: list[Any] = []
    before, ends, position = 0, False, -MOST
    drive = parity_waits.Drive()
    while not ends:
        page = connection.execute(JOBS, (position, JOB_ROWS, task)).fetchall()
        rows += [row for row in page if row[2] == coordinator.MODE]
        whole = len(page) < JOB_ROWS
        if not whole:
            position = -int(page[-1][0])
        if whole or page[-1][1] < begin:
            before += 1
            kept = [parity_waits.Row(row[1], *row[3:]) for row in reversed(rows)]
            kept += [stop for stop in stops if whole or stop.at >= page[-1][1]]
            kept.sort(key=lambda row: row.at)
            whole = whole or linked >= since
            drive = parity_waits.Drive.of(
                kept, pull[1], heads, newest, whole=whole, led=led, beside=beside, times=times, since=linked
            )
            ends = whole or drive.at(begin) is not None or before > BEFORE_PAGES
    return drive


Ends = dict[tuple[UUID, int], tuple[datetime | None, datetime | None]]
"""When a pull request was closed for good, and when it was reopened last (`parity_waits.Link`)."""


def _beside(
    connection: Any, pull: tuple[UUID, int], links: Iterable[Sequence[Any]]
) -> tuple[dict[str, set[int]], dict[tuple[str, int | None], list[parity_waits.Time]], Ends]:
    """The other pull requests of the task than `pull` that had each head, and when each did, it itself under None
    (`parity_waits.Drive.of`), and when each of all was closed and reopened. Every head of theirs counts, also one
    `pull` never had: whose the row before was says which of them the task still drives. `TooMany` where their heads
    changed more than `MOVES` times."""
    beside: dict[str, set[int]] = {}
    times: dict[tuple[str, int | None], list[parity_waits.Time]] = {}
    ends: Ends = {}
    numbers: dict[UUID, set[int]] = {}
    for number, _, repo, _ in links:
        numbers.setdefault(repo, set()).add(int(number))
    count = 0
    for repo, every in numbers.items():
        for start in range(0, len(every), PLACES):
            part = sorted(every)[start : start + PLACES]
            moves: dict[tuple[int, str], set[tuple[datetime | None, bool]]] = {}
            for number, sha, ended, reopened in _all(connection, NEWEST_HEADS, (repo, part)):
                moves[int(number), str(sha)] = {(None, True)}
                ends[repo, int(number)] = ended, reopened
            for number, at, old, new in _moves(connection, repo, part, MOVES - count):
                count += 1
                for sha, came in ((old, False), (new, True)):
                    if sha is not None:
                        moves.setdefault((number, str(sha)), set()).add((at, came))
            for (number, sha), kept in moves.items():
                own = (repo, number) == pull
                times.setdefault((sha, None if own else number), []).extend(parity_waits.times_at(kept))
                if not own:
                    beside.setdefault(sha, set()).add(number)
    return beside, times, ends


def _moves(
    connection: Any, repo: UUID, numbers: Iterable[int], most: int
) -> Iterator[tuple[int, datetime, str | None, str | None]]:
    """Every change of the head of the pull requests, page by page (`HOLDERS`); `TooMany` where there are more than
    `most`."""
    after = {number: (parity.EVER, UUID(int=0)) for number in numbers}
    whole = False
    while not whole:
        ats, idents = zip(*after.values(), strict=True)
        page = connection.execute(HOLDERS, ([*after], [*ats], [*idents], repo, ROWS, ROWS)).fetchall()
        most -= len(page)
        if most < 0:
            raise TooMany
        for number, at, ident, old, new in page:
            after[int(number)] = max(after[int(number)], (at, ident))
            yield int(number), at, old, new
        whole = len(page) < ROWS


def read(
    connection: Any,
    repo: Repo,
    number: int,
    since: datetime,
    *,
    now: datetime,
    mirrored: bool,
    known: Mapping[str, routes.Chain],
    leading: parity_led.Leading,
) -> parity.History:
    """What the hub kept of the pull request (`parity.History`); `TooMany` when a statement does not read it whole.
    `since` is the begin of the compared day, `known` the release chain of every repository (`jobs.chains`),
    `leading` when the hub led each workgroup since then."""
    pull = (repo.id, number)
    row = connection.execute(PULL, pull).fetchone()
    head, pull_id, base, ref, alias, fork, measuring, waited, earlier, updated, merged_at = row
    lifted = [(parity.PERSON, at) for at in waited]
    lifted += [(parity.EARLIER, earlier)] if earlier is not None else []
    chain = repo_names.entry(known, repo.full_name) or known.get(f"alias:{alias}")
    route = None
    if chain is not None and fork is not None:
        route = routes.classify(chain, head_ref=ref, base=base, fork=fork).kind
    intents = [
        parity.Intent(row[0], row[1], row[2], row[3], dict(row[4] or {}), frozenset(row[5] or ()), row[6])
        for row in _all(connection, INTENTS, pull)
    ]
    changes = tuple(parity.Change(*row) for row in _all(connection, CHANGES, pull))
    reviews = tuple(parity.Review(*row) for row in _all(connection, REVIEWS, pull))
    tasks = sorted(_all(connection, TASKS, (*pull, *pull)))
    heads = {str(head), *(i.head for i in intents)}
    heads |= {value for c in changes if c.kind == "head" for value in (c.old, c.new) if value is not None}
    orders = [("conflict", str(row[0]), row[1]) for row in _all(connection, FIXES, (pull_id,)) if row[0] in heads]

    files = _light_files(connection, repo, number)
    mirror = _mirror(connection, repo, now, mirrored)
    events: list[Any] = []
    actors = None
    runs: dict[str, Any] = {"runs": None}
    if mirror is not None:
        events = _all(connection, MIRRORED, (mirror[0], number, mirror[1]))
        actors = tuple((row[1] == "converted_to_draft", row[2], row[3]) for row in events if row[1] is not None)
        branch = events[0][4:6] if events else None
        runs = {"runs": ()}
        if files:
            runs = _runs(connection, mirror, (number, branch), sorted(heads), files, intents=intents)
    merged = _all(connection, MERGED, (repo.org_id, repo.full_name.lower(), number))
    history = parity.History(
        head=str(head),
        intents=tuple(intents),
        changes=changes,
        reviews=reviews,
        jobs=tuple(orders),
        **runs,
        light=tuple(files),
        route=route,
        fork=bool(fork),
        chain_branch=chain is not None and not fork and chain.is_long_lived(ref),
        measured=bool(measuring),
        person_retries=light.manual_retry(repo.full_name),
        platform_runs=light.platform_runs(repo.full_name),
        actors=actors,
        merged_by=events[0][0] if events else None,
        merged_at=merged_at,
        requests=tuple((str(row[0]), str(row[1])) for row in merged),
        updated=updated,
        lifted=tuple(lifted),
    )
    begin = _judged_from(history, since - parity.LEFT_WITHIN)
    drives = tuple(
        _driven(connection, pull, task, heads, begin, led=leading.of(connection, org_id, wg_id))
        for task, org_id, wg_id in tasks
    )
    jobs = [job for drive in drives for job in drive.jobs]
    history = replace(history, jobs=(*jobs, *orders), drives=drives)
    seen = _all(connection, STATUSES, (*pull, touched(history, since - parity.LEFT_WITHIN)))
    statuses = [parity.Intent("status", row[0], row[1], detail={"description": row[2] or ""}) for row in seen]
    return replace(history, intents=(*history.intents, *statuses))


def _settled(now: datetime) -> date:
    """The newest day that ended at least `SETTLE` ago."""
    return (now.astimezone(UTC) - SETTLE).date() - timedelta(days=1)


def _oldest(now: datetime) -> datetime:
    """A time before every result of the days a pass goes back to."""
    return datetime.combine(_settled(now) - timedelta(days=BACK), time(), UTC)


def due(next_day: date | None, now: datetime) -> date | None:
    """The day to compare: the next one of the repository (`_next`), at most `BACK` days back, or without one the newest
    that settled (module docstring); None while none is due."""
    last = _settled(now)
    day = last if next_day is None else max(next_day, last - timedelta(days=BACK - 1))
    return day if day <= last else None


class Earlier(NamedTuple):
    """A row that began a day of the repository or ended a result of it (`BEGUN`, `COMPARED`)."""

    seq: int
    at: datetime
    day: date
    event: str
    rules: int
    """The number of the rules (`RULES`); 0 in the rows of an older hub."""


def _earlier(connection: Any, repo: Repo, since: datetime, position: int = 0) -> list[Earlier]:
    """The repository's results the newest first, those behind `position` back to `since` and never fewer than the
    newest page has."""
    found: list[Earlier] = []
    before = -MOST
    while True:
        rows = connection.execute(EARLIER, (repo.org_id, str(repo.id), before, -position, RESULTS)).fetchall()
        found += [
            Earlier(row[0], row[1], date.fromisoformat(row[2]), row[3], row[4] or 0)
            for row in rows
            if row[3] in (BEGUN, COMPARED)
        ]
        if len(rows) < RESULTS or rows[-1][1] < since:
            return found
        before = -int(rows[-1][0])


def _next(earlier: Iterable[Earlier]) -> date | None:
    """The day after the last one the repository recorded, or its first one while that is only `begun`; None before. A
    day that was compared again never moves it back."""
    return max((e.day + timedelta(days=0 if e.event == BEGUN else 1) for e in earlier), default=None)


class Due(NamedTuple):
    """A day to compare."""

    day: date
    seen: datetime | None = None
    """When it was compared first; None for a new day."""
    position: int = 0
    """The position in the audit of the repository's newest result the choice of the day read."""


def _due(earlier: Sequence[Earlier], now: datetime) -> Due | None:
    """The next new day of the repository (`due`), else the newest one within `BACK` whose newest result has an older
    number of the rules (module docstring); None without either. `earlier`: its results, the newest first."""
    position = earlier[0].seq if earlier else 0
    day = due(_next(earlier), now)
    if day is not None:
        return Due(day, None, position)
    last = _settled(now)
    results: dict[date, list[Earlier]] = {}
    for one in earlier:
        if one.event == COMPARED and last - timedelta(days=BACK) < one.day <= last:
            results.setdefault(one.day, []).append(one)
    old = [day for day, found in results.items() if found[0].rules < RULES]
    return Due(max(old), results[max(old)][-1].at, position) if old else None


def _begin(pool: Any, repo: Repo, day: date, now: datetime) -> None:
    """Record the repository's first day before it is compared, once."""
    with transaction(pool) as connection:
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        if not _earlier(connection, repo, now):
            append_audits(connection, _audited(repo, day, now, [{"event": BEGUN}]))


def _listed(cases: Sequence[tuple[int, parity.Case]]) -> list[tuple[int, parity.Case]]:
    """The unexplained `cases` that get a row of their own, in their order: at most `LISTED`, of every kind and cause
    the first one, then of each the second one and so on, so that a frequent one never hides a rare one."""
    seen: Counter[tuple[str, str]] = Counter()
    places: list[tuple[int, int]] = []
    for n, (_, case) in enumerate(cases):
        places.append((seen[case.kind, case.cause], n))
        seen[case.kind, case.cause] += 1
    return [cases[n] for n in sorted(n for _, n in sorted(places)[:LISTED])]


def rows_of(
    repo: Repo,
    day: date,
    now: datetime,
    cases: Iterable[tuple[int, parity.Case]],
    *,
    judged: int,
    unread: Sequence[int],
    led: parity_waits.Led = (),
) -> list[AuditRow]:
    """The audit rows of a repository's day, `compared` last (module docstring)."""
    kept = list(cases)
    counts: Counter[tuple[str, str, str]] = parity.counted(case for _, case in kept)
    differences = [(number, case) for number, case in kept if case.result == parity.UNEXPLAINED]
    listed = _listed(differences)
    shown = Counter((case.kind, case.cause) for _, case in listed)
    details: list[dict[str, str | int | bool | None]] = []
    for (kind, result, cause), count in sorted(counts.items()):
        left = {"unlisted": count - shown[kind, cause]} if result == parity.UNEXPLAINED else {}
        details.append({"event": "counted", "kind": kind, "result": result, "cause": cause, "cases": count, **left})
    details += [
        {
            "event": "difference",
            "number": number,
            "head": case.head,
            "kind": case.kind,
            "cause": case.cause,
            "happened_at": format_time(case.at),
            # a code by the CHECK of `hub.core_pull_intent_run.outcome`, never a text
            **({} if case.outcome is None else {"outcome": case.outcome}),
        }
        for number, case in listed
    ]
    details += [{"event": "unread", "number": number} for number in unread[:LISTED]]
    totals = parity.totals(counts)
    details.append(
        {
            "event": COMPARED,
            "pulls": judged,
            "unread": len(unread),
            **totals,
            "listed": len(listed),
            "unlisted": len(differences) - len(listed) + max(len(unread) - LISTED, 0),
            "no_data": totals["compared"] == 0,
            "rules": RULES,
            "led_seconds": parity_led.seconds(led, *_span(day)),
        }
    )
    return _audited(repo, day, now, details)


def _audited(
    repo: Repo, day: date, now: datetime, details: Iterable[dict[str, str | int | bool | None]], result: str = "ok"
) -> list[AuditRow]:
    return [
        AuditRow(
            at=now,
            actor_kind="hub",
            action=ACTION,
            result=result,
            org_id=repo.org_id,
            wg_id=repo.wg_id,
            target_kind="core_repo",
            target_id=str(repo.id),
            detail={"repository": repo.shown, "day": day.isoformat(), **detail},
        )
        for detail in details
    ]


def _span(day: date) -> tuple[datetime, datetime]:
    since = datetime.combine(day, time(), UTC)
    return since, since + timedelta(days=1)


def compare(
    pool: Any,
    repo: Repo,
    asked: Due,
    now: datetime,
    *,
    mirrored: bool,
    known: Mapping[str, routes.Chain],
) -> dict[str, int]:
    """Compare a day of the repository and record its result once for the number of the rules; the totals (empty when it
    was recorded already)."""
    day, wg = asked.day, cast(UUID, repo.wg_id)
    since, until = _span(day)
    with transaction(pool) as connection:
        numbers, ended = pulls(connection, repo, since, until)
    with transaction(pool) as connection:
        leading = parity_led.Leading(repo.org_id, wg, since, now)
        led = leading.of(connection, repo.org_id, wg)
    cases: list[tuple[int, parity.Case]] = []
    unread: list[int] = []
    judged = 0
    for number in numbers:
        try:
            with transaction(pool) as connection:
                history = read(
                    connection, repo, number, since, now=now, mirrored=mirrored, known=known, leading=leading
                )
            found = (
                parity.judge(history, since, until)
                if asked.seen is None
                else parity.judge_again(history, since, until, asked.seen)
            )
            cases += [(number, case) for case in found]
            judged += bool(found) or number not in ended  # one that ended before the day counts for its cases alone
        except TooMany:  # it would not read whole the next time either; every other error leaves the day due (`run`)
            LOG.warning("prflow.parity repo=%s number=%d day=%s has too many rows", repo.id, number, day)
            unread.append(number)
    rows = rows_of(repo, day, now, cases, judged=judged, unread=unread, led=led)
    with transaction(pool) as connection:
        # under the lock of the chain, so two hub processes never record the same day twice by the same rules
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        newer = _earlier(connection, repo, since, asked.position)
        if any(one.event == COMPARED and one.day == day and one.rules >= RULES for one in newer):
            return {}
        append_audits(connection, rows)
    return parity.totals(parity.counted(case for _, case in cases))


def _failed(pool: Any, repo: Repo, day: date, now: datetime, error: Exception) -> None:
    """Record that the comparison of the day failed (module docstring), unless the newest row of the repository says so
    already. Where the database takes no row either, only the log and the count of the pass say it."""
    try:
        with transaction(pool) as connection:
            connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            newest = connection.execute(EARLIER, (repo.org_id, str(repo.id), -MOST, 0, 1)).fetchone()
            if newest is None or (newest[2], newest[3]) != (day.isoformat(), FAILED):
                detail: dict[str, str | int | bool | None] = {"event": FAILED, "error": type(error).__name__[:64]}
                append_audits(connection, _audited(repo, day, now, [detail], FAILED))
    except Exception:
        LOG.exception("prflow.parity repo=%s day=%s could not record that it failed", repo.id, day)


def run(context: Any) -> dict[str, int]:
    """One pass (module docstring); the totals of the days it recorded (empty while off)."""
    switches = context.config.features
    if not switches.enabled(HUB_PR_ORCHESTRATION):
        return {}
    from .jobs import chains  # noqa: PLC0415 - `jobs` imports this module for its job list

    known = chains()
    now = context.clock()
    mirrored = switches.enabled(GITHUB_MIRROR) and switches.enabled(GITHUB_MIRROR_CHECKS_MODEL)
    with transaction(context.pool) as connection:
        repos = [Repo(*row) for row in connection.execute(REPOS).fetchall()]
    counted: Counter[str] = Counter()
    for repo in repos:
        if repo.wg_id is None:  # nobody could read the result
            LOG.warning("prflow.parity repo=%s org=%s has no default workgroup", repo.id, repo.org_id)
            continue
        day = _settled(now)
        try:
            with transaction(context.pool) as connection:
                earlier = _earlier(connection, repo, _oldest(now))
            asked = _due(earlier, now)
            if asked is None:
                continue
            day = asked.day
            if not earlier:
                _begin(context.pool, repo, asked.day, now)
            found = compare(context.pool, repo, asked, now, mirrored=mirrored, known=known)
        except Exception as error:  # one repository's failure never stops the others; its day stays due
            LOG.exception("prflow.parity repo=%s day=%s failed", repo.id, day)
            _failed(context.pool, repo, day, now, error)
            counted["failed"] += 1
            continue
        counted.update({"days": int(bool(found)), **found})
        LOG.info("prflow.parity repo=%s day=%s %s", repo.id, asked.day, " ".join(f"{k}={v}" for k, v in found.items()))
    return dict(counted)


JOBS_OF_PARITY = (Job("prflow.parity", INTERVAL_SECONDS, run, initial_delay_seconds=60.0),)
"""The job of the comparison (`agent_hub.prflow.jobs.JOBS`)."""
