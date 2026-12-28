"""The state of the light checks as one entry on the page of each pull request (ADR-2915).

GitHub never lists the check runs of a `workflow_dispatch` run among the checks of a pull request (ADR-2111), and the
hub starts the light checks exactly so (`prflow.dispatch`). The page of a pull request therefore said "All checks have
passed" while its CI had not started, ran or was red. This job writes the check run `CONTEXT` of the App `dfx-agent` on
the head instead, which GitHub lists there (its `statusCheckRollup`) and draws by its state (ADR-3794): `queued` while
the light checks wait, with what they wait for as its title, `in_progress` while they run and its conclusion at the end.
A commit status knows no state "running": its `pending` is the yellow dot of something that waits.

**Who gets an entry** (`_eligible`): every open pull request of a listed, coordinated repository whose light checks the
hub starts - on the ordinary route of its release chain, not from a fork, with light workflows (`light.LIGHT`, else the
trusted `lifecycle.light_workflows`) and a base whose trusted lifecycle requires a workflow -, never one of a repository
whose light checks the platform runs itself (`light.platform_runs`).

**What it says** (`of_runs`, `waiting`), always of exactly the head commit, since a status hangs on its commit:

- no run of the light workflows on the head: no entry while the pull request's own task has the next step (below), else
  `pending` with the true reason, linked to the page of the pull request on agent.dfx.swiss. A new head starts here
  again. Only a review is ever carried to a later head (the visual baseline carry of ADR-1525), never a result of the
  light checks: the entry then says that Review 1 is carried over, and the head still needs a run of its own;
- a run that has not ended: `pending`, "runs", linked to exactly that run - the one entry that is `in_progress` on
  GitHub, every other `pending` one is `queued`;
- ended: `success` only when the newest run of every light workflow succeeded; `failure` for a failed one; `error` for a
  run cancelled, skipped or ended without a result. Nothing but `success` is ever green. A run that skipped every job
  ran nothing, so it decides only where no other run of its workflow is there (`_newest`).
- a start that brought no run, or not the run of every workflow, and that no other start follows (`_over`): `error` with
  the same true words instead of `pending`. A later start or a run by hand takes its place like any other change. Only a
  start of the open cycle counts: a pull request reopened at the same head waits for a new one. The
  entry of a pull request that was closed or merged `NO_RUN` ago without a run ends so as well (`_ENDED`, `UNRUN`), and
  a run that arrives in the mirror within `FOLLOW` of that end still takes its place.

**Before a clean Review 1, and with a conflict** (`_awaited`; the owner's decision of 2026-12-27) a head gets an entry
only when it waits for something other than its own author's work: Review 1 ordered or running (`ORDERED`, `RUNNING`), a
person, no task that leads it or a task whose coordinator is off. The last three are the platform's own matter and no
word about the code, so the entry says only that the checks did not start and links the page on agent.dfx.swiss that
shows who waits for whom (`ON_PLATFORM`, #3317). It reads
the state the coordinator keeps of exactly this head (`_LEADS`) and decides nothing. While the task works on it
(`WORKING`, `WORK_STEPS`), and while the hub itself has to read or judge something, there is no entry at all. GitHub
deletes no check run, so a head that has one already gets the true words instead of the outdated ones (`_silent`);
the next push starts without any. The hub starts the light checks of a head no task leads without a review (`unled`), so
the entry names the state of that start in place of `ON_PLATFORM` unless a conflict or a merge blocker is there. The
words name no moving value, so a wait costs no request while it stays the same.
A head without the entry is neither merged early nor held: nothing reads the entry ("No check of the head").

The runs are those of the hub's mirror of GitHub's `workflow_run` deliveries (`hub.gh_workflow_run`, ADR-2032 S4), so a
run a person or a session starts by hand on the head shows in the same entry, and nothing polls GitHub. A run of an
event in `LISTED` is on the page by itself: a head whose light checks all ran so gets no second entry; an entry written
before it follows it.

**A head that moves.** A dispatch names a branch, so a start sent for one head may run on the next one, where the
workflow's first step refuses it. A run on a head that no start of its own explains, created within `MOVED` after the
start of another head of the same pull request, says nothing about the head unless it succeeded (`_own_runs`): only the
first such run of each workflow, and none of a workflow that ran on that other head since its start, so a run a person
starts by hand shows. Only one started in those two minutes before the start's own run came is left out in its place.
None is left out that was run again, or after a run of its workflow that succeeded on the head, so a later run
that fails is never hidden behind a green one, and a start that surely started no run (`stale`, never sent, refused by
GitHub for good or for its rate limit: `Start.ran_nothing`) leaves none out; any other failed one may have reached
GitHub.
The entry of a head that is no longer the head of an open pull request (pushed over, merged, closed) follows its run
to the end (`_LEFT`) for `FOLLOW`. One without a run on a head pushed over stays as it is: GitHub shows only the newest
head's entries on the page. What is left out while the head is open is left out then as well (`_past`), and a failed
write of a pull request that ended is tried again as before (`_ENDED`). The entries that ended without a run are read
apart from those that still wait (`_FOLLOWED`), and a scan too long for one pass goes on in the next (`_past_heads`), so
no number of them keeps another one from its turn.

**Writing.** Every `INTERVAL_SECONDS` one pass reads the hub's tables in pages of `PAGE` and posts, outside every
transaction and every request of the Agent API, only the entries that differ from the last one posted
(`hub.core_head_light`), at most `POSTS` a pass, runs before waits: a head costs one request of GitHub's quota per
change of its state. A check run that ended never changes back, so a head whose light checks begin again gets a new one,
and GitHub shows the newest of a name. A failed write is tried again after `RETRY_FIRST`, doubled up to `RETRY_MAX`,
with the entry of that time, also when it is the last one posted: the failed one may have reached GitHub. One sent
without a usable answer (`unclear:<code>`) is kept as posted when it is the first of its head or says that a run goes,
so the entry GitHub may show is followed like any other; its check run is found by its name in the mirror
(`checkrun.ORPHAN`). GitHub's rate limit ends the pass. The writer is the coordination executor's
(`checkrun.CheckWriter`: DFX Agent's App, role `coordinator`, operation `run.display`), only for a repository of its
organization's scope; a development or staging hub has no provider and reads and writes nothing. While the mirror
is rebuilt the pass does nothing, and an entry with a run is never taken back to "waits" because the mirror holds the
run no more.

**A head from before ADR-3794** has the entry as a commit status (`Head.status`), which GitHub neither deletes nor turns
into a check run. It keeps that form until its next push, with the operation `status.hub`: it still says what the head
waits for and gets its result, but it never says that something runs. The run itself shows as a check run of its own
(`prflow.runchecks`).

**No check of the head.** Like the hub's `agent/hub` the entry is left out wherever checks are judged
(`automerge.rules.checks.HUB_STATUSES`), it moves no `changed_at` (`hub.core_pull_changed_by`) and it is not part of
`hub.core_pull.ci` (`pulls.derive.LIGHT_STATUS`), so no decision of the hub waits for it or reads it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import personwaits
from agent_hub.automerge import review_columns
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light, machine
from agent_hub.coordinator import store as coordinator
from agent_hub.coordinator.writes import RATE_LIMITED, SENT
from agent_hub.crypto.encoding import parse_time
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import HUB_PR_ORCHESTRATION, RECORDS_DECIDE
from agent_hub.ghmirror import ci
from agent_hub.jobs import Job
from agent_hub.mergepolicy import inputs
from agent_hub.operations.pullpage import prefix
from agent_hub.pulls.derive import LIGHT_STATUS

from . import checkrun, dispatch, live, plan, routes, store, unled
from .checkrun import DONE, GONE, LIMITED, UNCLEAR, CheckWriter

LOG = logging.getLogger("agent_hub.prflow")
CONTEXT = LIGHT_STATUS
INTERVAL_SECONDS = 15.0
PAGE = 100
"""The heads one statement reads at most."""
PAGES = 50
"""The pages one pass reads at most, of the open pull requests and of each scan of `BEHIND`."""
POSTS = 15
"""The entries one pass posts at most: 60 a minute, below GitHub's secondary limit of 80 content-creating requests."""
ROLE, OPERATION = "coordinator", "status.hub"
"""The provider's role and operation of the write on a head whose entry is a commit status (`dfx_app.json`,
ADR-1759)."""
STATUS, CHECK_RUN = "status", "check_run"
"""The forms of an entry (`hub.core_head_light.form`)."""
MOVED = timedelta(minutes=2)
"""How long after a start of another head a run may still be that start's (`_own_runs`)."""
SKEW = timedelta(seconds=5)
"""How far GitHub's clock may run behind the hub's when a run is compared with a start."""
FOLLOW = timedelta(hours=24)
"""How long the entry of a head left behind follows its run."""
NO_RUN = timedelta(minutes=10)
"""How long after its start a run is expected; later the entry says that GitHub shows none."""
SPARE = timedelta(minutes=5)
"""How long after the planner could record the next start the entry still waits for it (`_over`)."""
UNRUN = "ended without a run of the light checks"
"""For a pull request that was closed or merged before its light checks ran."""
RETRY_FIRST = timedelta(seconds=30)
RETRY_MAX = timedelta(minutes=15)
NO_CLIENT = frozenset(
    {
        *("cross_tenant", "role_refused", "unknown_operation", "permission_missing", "head_read_mismatch"),
        *("repo_outside_account", "repo_outside_scope", "not_granted", "forbidden", "refused", "token_refused"),
        *("scope_mismatch", "org_not_bound", "identity_mismatch", "installation_ambiguous", "installation_unbound"),
        *("installation_mismatch", "installation_missing", "installation_suspended"),
    }
)
"""The lasting refusals of the provider while the client of a start is made (`DfxAppProvider._client`), before its first
request. The provider asks the same again before each request; that an answer changes between two requests of one start
is left out of account. Without `unauthorized`, which GitHub also answers to a request itself."""
BEFORE_SENDING = NO_CLIENT | {"manual_retry", "not_found", "unknown_kind", live.PLATFORM_CI, live.NO_LIGHT}
"""The refusals of a start before its first request (`dispatch.Dispatcher.write`, `live.GitHubWriter.write`)."""
MISSING = "ended without a result: "
"""With the workflows of which no run came, beside at least one that has a run."""
LISTED = frozenset({"pull_request", "pull_request_target", "push"})
"""The events whose runs GitHub lists on the page of the pull request by itself."""
ORDERED = "Review 1 ordered at"
"""With the time of the order, until its job reached the session."""
RUNNING = "Review 1 runs"
"""With "since HH:MM UTC" where the hub knows when its job reached the session."""
ON_PLATFORM = "not started: the reason is on agent.dfx.swiss"
"""For a wait for a person, a draft a person holds, no task and a coordinator that is off: GitHub is told nothing about
persons and tasks."""
SETTLE = unled.SETTLE
"""How long after its opening a pull request without a task gets no entry: the link of its task is stored after GitHub
told the hub of the pull request, and an entry once written stays on the head."""
WORKING = frozenset(
    {
        machine.TURN_OPEN,
        machine.WORK_RUNNING,
        machine.QUICK_RUNNING,
        machine.FIX_RUNNING,
        machine.AUTO_FIX,
        machine.OTHER_JOB,
        machine.CHANGE_UNREAD,
        machine.CARRY_PENDING,
        machine.NO_CHANGE_YET,
    }
)
"""The coordinator's reasons of a wait (`machine.WAITS`) that count as the author's own work: no entry."""
WORK_STEPS = frozenset({machine.QUICK, machine.FIXING, machine.CONFLICT})
"""The coordinator's steps whose job the author's session works on: no entry."""
ASKS = frozenset({machine.PERSON_WAIT, machine.PERSON_ASKED})
RUNS = "runs"
PENDING, SUCCESS, FAILURE, ERROR = "pending", "success", "failure", "error"
FAILED = frozenset({"failure", "timed_out", "startup_failure"})
"""The conclusions of a run that failed; every other one but `success` is no result (`ERROR`)."""

_MIRRORED = (
    " LEFT JOIN LATERAL (SELECT m.id, m.owner FROM hub.gh_repo m WHERE m.full_name = r.full_name"
    " AND m.owner = split_part(r.full_name, '/', 1) ORDER BY m.as_of DESC LIMIT 1) m ON true"
)
"""The repository in the mirror of GitHub, as its own owner's hook delivered it (`ghmirror.compare`)."""
_STARTS = "i.kind IN ('ci_dispatch', 'ci_recover') AND (i.detail ->> 'records') = 'true'"
_OTHER_RAN = (
    " ARRAY(SELECT DISTINCT w.workflow_file FROM hub.gh_workflow_run w WHERE w.repository_id = m.id"
    "   AND w.head_sha = o.head_sha AND w.owner = m.owner AND w.workflow_file IS NOT NULL"
    "   AND w.created_at >= o.ran_at - %(skew)s::interval)"
)
"""The workflows that ran on the head of `o` (`_other_start`) since its start."""


def _other_start(bound: str = "") -> str:
    """The join `o`: the newest sent start of another head of the pull request `p` (`core_pull_intent_pull`), its head
    and its outcomes; `bound` is one more condition of its claim `x`."""
    return (
        " LEFT JOIN LATERAL (SELECT x.ran_at, i.head_sha,"
        "   ARRAY(SELECT z.outcome FROM hub.core_pull_intent_run z WHERE z.org_id = i.org_id AND z.key = i.key)"
        "   AS outcomes FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run x"
        "   ON x.org_id = i.org_id AND x.key = i.key WHERE i.repo_id = p.repo_id AND i.number = p.number"
        "   AND i.head_sha <> p.head_sha AND x.outcome = 'claimed' AND " + _STARTS + bound + ""
        "   AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run y WHERE y.org_id = i.org_id AND y.key = i.key"
        "     AND (y.outcome = 'stale' OR starts_with(y.outcome, 'refused:unsent_')"
        "       OR starts_with(y.outcome, 'refused:limited_')))"
        "   ORDER BY x.ran_at DESC, x.id DESC LIMIT 1) o ON true"
    )


_HEADS = (
    "WITH page AS MATERIALIZED (SELECT p.* FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND (p.repo_id, p.number) > (%(repo)s, %(number)s) ORDER BY p.repo_id, p.number LIMIT %(limit)s)"
    " SELECT p.org_id, p.repo_id, p.number, r.full_name, r.alias, p.head_sha, p.base, p.head, p.labels,"
    " COALESCE(p.mergeable = 'conflict' AND p.mergeable_current AND p.mergeable_head_sha = p.head_sha, false),"
    " p.review1_on_head, f.facts ->> 'draft_hold', f.facts ->> 'draft_held_at',"
    " f.facts -> %(policy)s -> 'config' -> 'lifecycle',"
    " CASE WHEN g.id IS NULL THEN (f.facts ->> 'fork')::boolean"
    "   ELSE g.head_repository_id IS DISTINCT FROM g.repository_id END,"
    " m.id, m.owner, s.recorded_at, s.ran_at, s.outcomes, o.ran_at,"
    " l.state, l.description, l.target_url, l.run_id, COALESCE(l.tries, 0), l.next_at, l.form, l.check_run_id,"
    " " + _OTHER_RAN.lstrip(", ") + ", o.outcomes,"
    " s.cycle = (SELECT count(*)::text FROM hub.core_pull_change c WHERE c.repo_id = p.repo_id"
    "   AND c.number = p.number AND c.kind = 'reopened'),"
    " CASE WHEN s.limited THEN (SELECT count(*) FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id"
    "     AND i.number = p.number AND i.head_sha = p.head_sha AND " + _STARTS + ""
    "     AND COALESCE(i.detail ->> 'cycle', '0') = s.cycle AND COALESCE(i.detail ->> 'reason', '') = s.reason"
    "     AND EXISTS (SELECT 1 FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key"
    "       AND starts_with(x.outcome, 'refused:limited_'))) > %(tries)s"
    "   WHEN s.ran_at IS NULL OR 'stale' = ANY(s.outcomes) THEN EXISTS (SELECT 1 FROM hub.core_pull_intent i"
    "     WHERE i.repo_id = p.repo_id AND i.number = p.number AND i.head_sha = p.head_sha"
    "     AND i.recorded_at >= s.recorded_at AND i.kind = 'ask' AND i.detail ->> 'reason' = 'ci_lost'"
    "     AND COALESCE(i.detail ->> 'cycle', '0') = s.cycle)"
    "   ELSE false END, " + review_columns.COLUMNS + ""
    " FROM page p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number" + _MIRRORED + ""
    " LEFT JOIN hub.gh_pull g ON g.repository_id = m.id AND g.number = p.number AND g.owner = m.owner"
    " LEFT JOIN hub.core_head_light l ON l.repo_id = p.repo_id AND l.head_sha = p.head_sha"
    " LEFT JOIN LATERAL (SELECT i.recorded_at, (SELECT min(x.ran_at) FROM hub.core_pull_intent_run x"
    "   WHERE x.org_id = i.org_id AND x.key = i.key) AS ran_at,"
    "   ARRAY(SELECT x.outcome FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key) AS outcomes"
    "   , EXISTS (SELECT 1 FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key"
    "     AND starts_with(x.outcome, 'refused:limited_')) AS limited,"
    "   COALESCE(i.detail ->> 'cycle', '0') AS cycle, COALESCE(i.detail ->> 'reason', '') AS reason"
    "   FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number AND i.head_sha = p.head_sha"
    "   AND " + _STARTS + " ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1) s ON true" + _other_start() + ""
    " ORDER BY p.repo_id, p.number"
)
"""One page of the open pull requests after a position (the partial index `core_pull_open_number`), each with its kept
facts, its last entry, the newest start of its head, the newest sent start of another head (`core_pull_intent_pull`)
with the workflows that ran there since and its outcomes, whether the head's start is of the pull request's open cycle
(`store.read_pull`, `cycle`) and whether no further attempt follows it (`Start.last`: more starts the rate limit refused
than `plan.LIMITED_TRIES`, counted as `store._lost_limited` does, or, after one that never reached the hub's call, the
question `ci_lost`; both are read only for such a start), and the review columns. The page is picked first
(`MATERIALIZED`): joined to every open pull request, the review columns made the planner scan the whole tables of the
reviews (ADR-1191)."""
_LEADS = (
    "SELECT h.repo_id, h.number, p.created_at, l.id IS NOT NULL, l.state, l.kept ->> 'head', l.kept ->> 'step',"
    " l.kept ->> 'wait_reason', l.kept -> 'order' ->> 'kind', l.kept -> 'order' ->> 'at',"
    " l.kept -> 'order' ->> 'delivered_at', " + personwaits.WAITS + ", l.task_state"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[]) AS h(repo_id, number)"
    " JOIN hub.core_pull p ON p.repo_id = h.repo_id AND p.number = h.number"
    " LEFT JOIN LATERAL (SELECT t.id, t.state AS task_state, m.state, CASE WHEN m.driver_state ->> 'repo' = r.full_name"
    " AND m.driver_state ->> 'number' = ct.number::text THEN m.driver_state"
    f" ELSE m.driver_state -> '{coordinator.OTHERS}' -> (r.full_name || '#' || ct.number) END AS kept"
    " FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id JOIN hub.task t ON t.id = ct.task_id"
    f" LEFT JOIN hub.task_mode m ON m.task_id = t.id AND m.mode = '{coordinator.MODE}'{coordinator.UNHANDED}"
    " WHERE ct.repo_id = h.repo_id AND ct.number = h.number AND t.state <> 'closed' AND "
    + coordinator._TASK_LINK
    + " ORDER BY coalesce(m.state = 'on', false) DESC, coalesce(t.id = p.responsible_task, false) DESC, t.id DESC"
    " LIMIT 1) l ON true"
)
"""When each of the pull requests was opened and whether an open task leads it, by the links and in the order the
coordinator picks it (`coordinator.store._TASK_LINK`, `SOLE`), with that task's own state, its mode and the state it
keeps of the pull request (`coordinator.store.key_of`). A task that handed the pull request back runs it itself and
counts as one without the mode (`UNHANDED`), behind any task that drives it."""
_ENTRY = (
    "SELECT l.org_id, l.repo_id, l.number AS named, l.head_sha, l.workflows, l.state, l.description, l.target_url,"
    " l.run_id, l.tries, l.next_at, l.form, l.check_run_id"
)


def _past(page: str, order: str, bound: str = "") -> str:
    """The statement of heads that are no longer the head of an open pull request: `page` picks them (`_ENTRY`, the time
    `at` of the position and the pull request's `number`), and each comes with what tells its own runs from those of
    another head's start, as in `_HEADS` (`_own_runs`): when the newest start of the head ran, and the newest sent start
    of another head. The page is picked first (`MATERIALIZED`), so only its rows look for their starts."""
    return (
        "WITH page AS MATERIALIZED (" + page + " LIMIT %(limit)s)"
        " SELECT p.org_id, p.repo_id, p.named, r.full_name, p.head_sha, p.workflows, m.id, m.owner,"
        " p.state, p.description, p.target_url, p.run_id, p.tries, p.next_at, p.at, p.number,"
        " s.ran_at, o.ran_at, o.outcomes," + _OTHER_RAN + ", p.form, p.check_run_id"
        " FROM page p JOIN hub.core_repo r ON r.id = p.repo_id" + _MIRRORED + ""
        " LEFT JOIN LATERAL (SELECT (SELECT min(x.ran_at) FROM hub.core_pull_intent_run x"
        "   WHERE x.org_id = i.org_id AND x.key = i.key) AS ran_at FROM hub.core_pull_intent i"
        "   WHERE i.repo_id = p.repo_id AND i.number = p.number AND i.head_sha = p.head_sha"
        "   AND " + _STARTS + " ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1) s ON true" + _other_start(bound) + ""
        " ORDER BY p.at, p.repo_id, " + order
    )


_LEFT = _past(
    _ENTRY + ", l.posted_at AS at, l.number FROM hub.core_head_light l JOIN hub.core_repo r ON r.id = l.repo_id"
    " WHERE l.state = 'pending' AND l.run_id IS NOT NULL AND l.posted_at > %(since)s AND r.full_name IS NOT NULL"
    " AND (l.posted_at, l.repo_id, l.head_sha) > (%(at)s, %(repo)s, %(head)s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = l.repo_id AND p.head_sha = l.head_sha"
    "   AND p.state = 'open') ORDER BY l.posted_at, l.repo_id, l.head_sha",
    order="p.head_sha",
    bound=" AND x.ran_at <= p.at",
)
"""One page of the heads left behind whose entry still says "runs", after a position (the partial index
`core_head_light_running`). A start of another head that ran after the entry was posted is one of a head pushed later,
whose run never lands here."""


def _closed(entry: str) -> str:
    """The statement of one page of the last heads of the pull requests closed or merged in a time, after a position
    (the partial index `core_pull_ended`), whose entry `l` meets `entry`, in the columns of `_LEFT`; each entry by the
    primary key of `hub.core_head_light`."""
    return _past(
        _ENTRY + ", p.closed_at AS at, p.number"
        " FROM hub.core_pull p JOIN hub.core_head_light l ON l.repo_id = p.repo_id AND l.head_sha = p.head_sha"
        " JOIN hub.core_repo r ON r.id = l.repo_id"
        " WHERE p.state <> 'open' AND (p.closed_at, p.repo_id, p.number) > (%(at)s, %(repo)s, %(number)s)"
        " AND p.closed_at <= %(until)s AND r.full_name IS NOT NULL AND (" + entry + ")"
        " AND NOT EXISTS (SELECT 1 FROM hub.core_pull o WHERE o.repo_id = l.repo_id AND o.head_sha = l.head_sha"
        "   AND o.state = 'open') ORDER BY p.closed_at, p.repo_id, p.number",
        order="p.number",
    )


_ENDED = _closed("(l.state = 'pending' AND l.run_id IS NULL) OR (l.state IS NOT NULL AND l.tries > 0)")
"""The heads whose entry waits for a run or whose last write failed: what the pass still has to post."""
_FOLLOWED = _closed(
    "l.state = 'error' AND l.tries = 0 AND (l.run_id IS NULL OR starts_with(l.description, %(missing)s))"
)
"""The heads whose entry ended without a run, also of only some workflows (`MISSING`), and is posted: followed for
`FOLLOW`, since a run may arrive in the mirror late. A statement of its own, so none of them ever takes the place of one
of `_ENDED` in a pass."""
BEHIND = (_LEFT, _ENDED, _FOLLOWED)
"""The scans of the heads that are no longer the head of an open pull request, in their order (`_past_heads`)."""
_RUNS = (
    "SELECT DISTINCT ON (w.repository_id, w.head_sha, w.id) w.repository_id, w.head_sha, w.id, w.workflow_file,"
    " w.status, w.conclusion, w.created_at, w.event, w.attempt"
    " FROM unnest(%(repos)s::bigint[], %(heads)s::text[], %(owners)s::text[]) AS h(repository_id, head_sha, owner)"
    " JOIN hub.gh_workflow_run w ON w.repository_id = h.repository_id AND w.head_sha = h.head_sha AND w.owner = h.owner"
    " WHERE w.workflow_file = ANY(%(files)s::text[])"
    " ORDER BY w.repository_id, w.head_sha, w.id, w.attempt DESC"
)
"""The runs of the light workflows on the heads of a page, each at its newest attempt (`gh_workflow_run_head`)."""
_POSTED = (
    "INSERT INTO hub.core_head_light AS l (repo_id, head_sha, org_id, number, workflows, state, description,"
    " target_url, run_id, posted_at, form, check_run_id, tries, next_at, failure)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (repo_id, head_sha) DO UPDATE SET number = EXCLUDED.number, workflows = EXCLUDED.workflows,"
    " state = EXCLUDED.state, description = EXCLUDED.description, target_url = EXCLUDED.target_url,"
    " run_id = EXCLUDED.run_id, posted_at = EXCLUDED.posted_at, form = EXCLUDED.form,"
    " check_run_id = EXCLUDED.check_run_id, tries = EXCLUDED.tries, next_at = EXCLUDED.next_at,"
    " failure = EXCLUDED.failure"
)
_FAILED = (
    "INSERT INTO hub.core_head_light AS l (repo_id, head_sha, org_id, number, workflows, form, tries, next_at, failure)"
    " VALUES (%s, %s, %s, %s, %s, 'check_run', %s, %s, %s) ON CONFLICT (repo_id, head_sha) DO UPDATE SET"
    " tries = EXCLUDED.tries, next_at = EXCLUDED.next_at, failure = EXCLUDED.failure,"
    " check_run_id = CASE WHEN EXCLUDED.failure = ANY(%s) THEN NULL ELSE l.check_run_id END"
)
STATEMENTS = (_HEADS, _LEADS, *BEHIND, _RUNS, _POSTED, _FAILED)
CONCLUSIONS: Mapping[str, str] = {SUCCESS: "success", FAILURE: "failure", ERROR: "cancelled"}
"""What the check run concludes with for each final state of an entry."""
"""`tests/platform/hub/prflow/test_cistatus_timing.py` times each."""
_AFTER: dict[str, tuple[datetime, UUID, int, str]] = {}
"""Where each scan of `BEHIND` goes on that the pass before did not finish: the time, repository, number and head of its
last row. A position of this process only, never a fact: after a restart every scan begins anew."""


@dataclass(frozen=True)
class Run:
    """A run of a light workflow on a head at its newest attempt."""

    id: int
    workflow: str
    """The file name below `.github/workflows`."""
    status: str
    conclusion: str | None
    created_at: datetime | None
    event: str | None
    attempt: int = 1

    @property
    def order(self) -> tuple[bool, datetime | int, int]:
        return (self.created_at is not None, self.created_at or 0, self.id)

    @property
    def skipped(self) -> bool:
        return self.status == "completed" and self.conclusion == "skipped"

    @property
    def result(self) -> str:
        """The state of the entry this run alone gives."""
        if self.status != "completed":
            return PENDING
        if self.conclusion == "success":
            return SUCCESS
        return FAILURE if self.conclusion in FAILED else ERROR


@dataclass(frozen=True)
class Entry:
    """What the entry says; `run_id` the run it links, None for the page of the pull request."""

    state: str
    description: str
    url: str
    run_id: int | None = None

    @property
    def runs(self) -> bool:
        """The entry says that the light checks run."""
        return self.state == PENDING and self.run_id is not None

    def body(self, sha: str) -> dict[str, Any]:
        """The entry as a check run (`display.refusal` holds the form)."""
        found: dict[str, Any] = {
            "name": CONTEXT,
            "head_sha": sha,
            "status": "in_progress" if self.runs else "queued" if self.state == PENDING else "completed",
            "details_url": self.url,
            "output": {"title": self.description, "summary": self.description},
        }
        if self.state != PENDING:
            found["conclusion"] = CONCLUSIONS[self.state]
        return found


@dataclass(frozen=True)
class Start:
    """The newest start of the light checks the hub recorded for a head (`hub.core_pull_intent`)."""

    recorded_at: datetime
    ran_at: datetime | None
    outcomes: tuple[str, ...]
    last: bool = False
    """The planner records no further attempt after it although it began no run: the budget of the rate limit is used up
    (`plan.LIMITED_TRIES`), or it was never sent and the question `ci_lost` was asked (`plan.TRIES`)."""

    @property
    def refused(self) -> str | None:
        """The code of a start that was not carried out or not confirmed (`unclear`), None for one that was or still can
        be."""
        for outcome in self.outcomes:
            if outcome == "failed" or outcome.startswith("refused:"):
                return outcome.removeprefix("refused:")
        return None

    @property
    def unclear(self) -> bool:
        """The start may have reached GitHub although it did not succeed: an error of the write (`failed`), no usable
        answer (`SENT`) or GitHub's own failure."""
        code = self.refused or ""
        return code == "failed" or code in SENT or code.startswith("github_5")

    @property
    def declined(self) -> bool:
        """The start surely began no run of any workflow, for a reason that passes by itself (`store.UNSENT`,
        `store.LIMITED`)."""
        return any(outcome.startswith((store.UNSENT, store.LIMITED)) for outcome in self.outcomes)

    @property
    def repeats(self) -> bool:
        """The start is `declined` and planned again."""
        return self.declined and not self.last

    def ran_nothing(self, workflows: int) -> bool:
        """The start surely started no run of the head's light workflows: refused before its first request or by
        GitHub's rate limit (`declined`), or the request of its one workflow refused for good. Of several workflows only
        one refusal is recorded, the first that passes by itself, else the first (`live.GitHubWriter._each`), so the
        others may have started."""
        code = self.refused
        nothing = workflows == 1 or code in BEFORE_SENDING or self.declined
        return code is not None and not self.unclear and nothing

    @property
    def sent(self) -> bool:
        return "claimed" in self.outcomes and self.refused is None and "stale" not in self.outcomes


@dataclass(frozen=True)
class Lead:
    """Who leads a pull request (`_LEADS`), and what the coordinator keeps of its head."""

    opened_at: datetime
    """When the pull request was opened."""
    task: bool = True
    """An open task leads it; the other fields are those of that task."""
    mode: str | None = None
    """The state of the task's mode `coordinator`, None while it never had the mode."""
    head: str | None = None
    step: str | None = None
    wait: str | None = None
    job: str | None = None
    ordered_at: datetime | None = None
    delivered_at: datetime | None = None
    person: bool = False
    """The pull request waits for a person (`agent_hub.personwaits`)."""
    busy: bool = False
    """A session of the task works now (`hub.task.state`)."""


@dataclass(frozen=True)
class Head:
    """A head with what decides its entry; `kept` is the last entry posted (`_keep`)."""

    org_id: UUID
    repo_id: UUID
    number: int
    repo: str
    sha: str
    workflows: tuple[str, ...]
    mirror: tuple[int, str]
    """The repository's ID and owner in the mirror."""
    kept: Entry | None
    tries: int
    next_at: datetime | None
    form: str = CHECK_RUN
    """How the entry shows on GitHub: `CHECK_RUN`, `STATUS` for one from before ADR-3794 (`status`)."""
    ident: int | None = None
    """GitHub's ID of the check run posted last; None also for a creation without a usable answer."""
    review1: str = "missing"
    carried: bool = False
    conflict: bool = False
    held: bool = False
    start: Start | None = None
    """The newest start of the head in the pull request's open cycle."""
    earlier_start: datetime | None = None
    """When the newest start of the head ran, if that was in an earlier open cycle: its run still says something about
    the head (`_own_runs`), but the reopened pull request gets a start of its own. Of a head left behind (`left`), which
    gets no start any more, in whatever cycle."""
    other_start: datetime | None = None
    other_ran: frozenset[str] = frozenset()
    """The workflows that ran on the head of `other_start` since: that start did not land here."""
    left: bool = False
    lead: Lead | None = None
    """Read only for a head without a clean Review 1 or with a conflict (`_led`)."""

    @property
    def status(self) -> bool:
        """The entry is a commit status and stays one (module docstring, "A head from before ADR-3794")."""
        return self.form == STATUS and self.kept is not None

    @property
    def due(self) -> bool:
        """Nothing before the start of its light checks is open: a clean Review 1 and no conflict."""
        return self.review1 == "clean" and not self.conflict


def _names(workflows: Iterable[str]) -> str:
    return ", ".join(workflows)


def _run_url(repo: str, run: Run) -> str:
    return f"https://github.com/{repo}/actions/runs/{run.id}"


def _newest(workflows: Sequence[str], runs: Iterable[Run]) -> dict[str, Run]:
    """The run that decides each workflow: its newest that was not skipped, else its newest."""
    found: dict[str, Run] = {}
    for run in sorted(runs, key=lambda run: (not run.skipped, run.order)):
        if run.workflow in workflows:
            found[run.workflow] = run
    return found


def _own_runs(head: Head, runs: Iterable[Run]) -> list[Run]:
    """The runs that say something about the head: without the ones a start of another head sent here (module docstring,
    "A head that moves"), at most the first of each workflow, since one start sends one run of each."""
    listed = list(runs)
    other, own = head.other_start, head.earlier_start if head.start is None else head.start.ran_at
    if other is None:
        return listed

    def may_stray(run: Run) -> bool:
        if run.created_at is None or run.result == SUCCESS or run.workflow in head.other_ran:
            return False
        if run.attempt > 1:
            return False  # run again on this head; its first attempt, which may have been green, is no longer read
        if run.event in LISTED or (own is not None and own - SKEW <= run.created_at):
            return False
        if any(seen.workflow == run.workflow and seen.result == SUCCESS and seen.order < run.order for seen in listed):
            return False  # left out, the earlier run would stay green, whatever this one says
        return other - SKEW <= run.created_at <= other + MOVED

    stray: dict[str, int] = {}
    for run in sorted(filter(may_stray, listed), key=lambda run: run.order):
        stray.setdefault(run.workflow, run.id)
    return [run for run in listed if stray.get(run.workflow) != run.id]


def _over(head: Head, now: datetime) -> bool:
    """No start follows the newest one of the head, which was carried out or refused: the planner records none after it
    (`plan._light`), or did not within `SPARE` of when it could. A person's hold keeps it from planning, so nothing is
    over then. The planner records a recovery only on fresh facts of the head: while they are out of date for longer
    than the wait, the entry is an `error` although the recovery may still come, and that start sets it back to
    `pending`. A start that was never sent is planned again, so it is over only once the planner gave up
    (`Start.last`)."""
    start = head.start
    if start is None or head.held:
        return False
    if start.ran_at is None or "stale" in start.outcomes:
        return start.last
    passed = now - start.ran_at
    if start.repeats:
        return passed > plan.UNSENT_WAIT_MAX + SPARE
    if light.manual_retry(head.repo):  # no recovery follows: only a run that may still come is waited for
        return passed > NO_RUN or start.ran_nothing(len(head.workflows))
    return passed > timedelta(seconds=plan.CI_WAIT_SECONDS) + SPARE  # the recovery is a start of its own by then


def of_runs(head: Head, runs: Iterable[Run], *, over: bool = False) -> Entry | None:
    """The entry the runs of the head give (module docstring); None without a run. The run that decides is linked: the
    first failed one, else the first without a result, else the first still running, else the newest. `over`: no
    further start brings a workflow without a run one (`_over`)."""
    deciding = _newest(head.workflows, _own_runs(head, runs))
    if not deciding:
        return None
    found = sorted(deciding.values(), key=lambda run: run.order)
    missing = [name for name in head.workflows if name not in deciding]
    for state in (FAILURE, ERROR, PENDING):
        for run in found:
            if run.result == state:
                said = {
                    FAILURE: f"failed: {run.workflow}",
                    ERROR: f"ended without a result ({run.conclusion or 'unknown'}): {run.workflow}",
                    PENDING: RUNS,
                }[state]
                return Entry(state, said[:140], _run_url(head.repo, run), run.id)
    last = found[-1]
    if missing:  # a head left behind gets no further run, nor one whose starts are over: what is missing has no result
        ended = head.left or over
        said = f"{MISSING}{_names(missing)}" if ended else f"waits for the run of {_names(missing)}"
        return Entry(ERROR if ended else PENDING, said[:140], _run_url(head.repo, last), last.id)
    return Entry(SUCCESS, "passed", _run_url(head.repo, last), last.id)


def waiting(head: Head, now: datetime, page: str) -> Entry | None:
    """The entry of a head without a run: the true reason it has none; None for no entry at all, only while the head has
    none yet (`_silent`). The words of a start that no other one follows (`_over`) are an `error`."""
    said = _start(head, now) if head.due else _awaited(head, now)
    if said is None:
        if head.kept is None:
            return None
        said = _silent(head)
    ended = said == _start(head, now) and _over(head, now)
    return Entry(ERROR if ended else PENDING, said[:140], page)


def _silent(head: Head) -> str:
    """The true words of a head that should have no entry but has one, which GitHub cannot delete."""
    waits = head.lead is not None and head.lead.person
    if waits and head.kept is not None and head.kept.description == ON_PLATFORM:
        return ON_PLATFORM  # stays while its task works: the entry never changes with each turn, but it never begins so
    if head.review1 == "defects":
        return "not started: Review 1 found a merge blocker"
    return "not started: " + ("conflict with the base branch" if head.conflict else "no clean Review 1 yet")


def _reviewing(head: Head, lead: Lead) -> str | None:
    """Review 1 of the head is ordered or runs, None for neither."""
    if lead.head != head.sha or head.review1 in ("clean", "defects"):
        return None
    if lead.step == machine.REVIEW_1 == lead.job:
        if lead.delivered_at is not None:
            return f"{RUNNING} since {lead.delivered_at:%H:%M} UTC"
        if lead.ordered_at is not None:
            return f"{ORDERED} {lead.ordered_at:%H:%M} UTC"
    return RUNNING if lead.wait == machine.REVIEW_RUNNING else None  # one the task started: the hub knows no time


def _works(head: Head, lead: Lead) -> bool:
    """The task works on the head, or the hub judges a new head only with its next pass. The coordinator names the wait
    for a person also while a session works and keeps the step of the last job, so there the session decides."""
    if lead.head not in (None, head.sha):
        return True
    if lead.wait in ASKS:
        return lead.busy
    return lead.wait in WORKING or lead.step in WORK_STEPS


def _awaited(head: Head, now: datetime) -> str | None:
    """What a head without a clean Review 1 or with a conflict waits for (module docstring); None while it waits for
    nothing but its own task's work or the hub's own reading."""
    lead = head.lead
    if lead is None:
        return None
    led = lead.task and lead.mode == "on"
    if led and ((reviewing := _reviewing(head, lead)) is not None or _works(head, lead)):
        return reviewing
    if lead.person or (led and (lead.wait in ASKS or lead.step == machine.ASKED)):
        # also for a task without the mode: its work comes first
        return None if lead.task and lead.busy else ON_PLATFORM
    if not lead.task:
        if now - lead.opened_at < SETTLE:
            return None
        starts = head.review1 in unled.WAIVED and not head.conflict  # the hub starts them without a review
        return _start(head, now) if starts else ON_PLATFORM
    return ON_PLATFORM if lead.mode == "off" else None


def _start(head: Head, now: datetime) -> str:
    """Why a head whose light checks are due (`Head.due`, or no task leads it) has no run."""
    start = head.start
    if start is not None and start.refused is not None:
        said = f"not started: the start was refused ({start.refused})"
        if start.unclear:
            said = f"the start is not confirmed, GitHub shows no run ({start.refused})"
    elif start is not None and start.sent and start.ran_at is not None:
        late = now - start.ran_at > NO_RUN
        said = "started by the hub, but GitHub shows no run" if late else "started, waits for the run"
    elif head.held:
        said = ON_PLATFORM
    elif start is not None and start.last:
        said = "not started: the hub could not send the start"
    else:
        said = "the start is due"
    return ("Review 1 carried over from the reviewed head; " if head.carried else "") + said


def desired(head: Head, runs: Sequence[Run], now: datetime, page: str) -> Entry | None:
    """The entry the head should show; None for no entry, or to leave the last one as it is."""
    if head.kept is None:
        deciding = _newest(head.workflows, _own_runs(head, runs))
        if len(deciding) == len(head.workflows) and all(run.event in LISTED for run in deciding.values()):
            return None  # the page lists these runs by itself
    found = of_runs(head, runs, over=_over(head, now))
    if found is not None:
        return found
    if head.left and head.kept is not None and head.kept.run_id is None:
        # one that ended before keeps its words; posted again only after a failed write (`run_pass`)
        return head.kept if head.kept.state == ERROR else Entry(ERROR, UNRUN, head.kept.url)
    if head.left and head.kept is not None and any(run.id == head.kept.run_id for run in runs):
        return Entry(ERROR, UNRUN, page)  # the run it links is another head's (`_own_runs`), and no other one comes
    if head.left or (head.kept is not None and head.kept.run_id is not None and not runs):
        return None  # the mirror holds the run no more: the entry stays
    return waiting(head, now, page)


class StatusWriter(CheckWriter):
    """The writer of the entry: `send` as a check run (`CheckWriter`), `post` as the commit status a head from before
    ADR-3794 has."""

    def post(self, org: str, repo: str, sha: str, entry: Entry) -> str:
        """`POST /repos/{repo}/statuses/{sha}` of the operation `status.hub`: `done` for GitHub's `201`, else
        `held:<code>` (nothing reached GitHub, or its rate limit answered), `unclear:<code>` (sent without a usable
        answer) or `refused:http_<status>`. A status written twice changes nothing on the page."""
        provider = self._source()
        if provider is None:
            return "held:no_provider"
        body = {"state": entry.state, "context": CONTEXT, "description": entry.description, "target_url": entry.url}
        try:
            client = provider.role(ROLE).client(OPERATION, repo, tenant=org)
            answer = client.request("POST", f"/repos/{repo}/statuses/{sha}", json=body)
        except DfxAppError as error:
            if error.code in LIMITED:
                return RATE_LIMITED
            unclear = error.code in SENT and not error.unsent
            return checkrun.code(UNCLEAR if unclear else "held:", error.code)
        if answer.status == 201:
            return DONE
        return f"unclear:http_{answer.status}" if answer.status >= 500 else f"refused:http_{answer.status}"


WRITER: list[Any] = [StatusWriter()]
"""The job's writer (tests set a double)."""


def _kept(state: Any, description: Any, url: Any, run_id: Any) -> Entry | None:
    return None if state is None else Entry(str(state), str(description), str(url), run_id)


def _required(lifecycle: object, base: str, labels: Iterable[str]) -> bool:
    """Whether the base requires light checks; an unread trusted file says nothing against it."""
    if not isinstance(lifecycle, Mapping):
        return True
    try:
        return bool(checks.required_lifecycle({"lifecycle": lifecycle}, base, frozenset(labels))[0])
    except (KeyError, TypeError):  # a kept configuration out of form is unread
        return True


def _eligible(row: Sequence[Any], chain: routes.Chain | None) -> Head | None:
    """The head of a row of `_HEADS` that gets an entry (module docstring), else None."""
    repo, sha, base, head_ref, lifecycle, fork, mirrored = row[3], row[5], row[6], row[7], row[13], row[14], row[15]
    if chain is None or fork is not False or mirrored is None or light.platform_runs(repo):
        return None  # an unknown head repository is no fork's only once the hub read it
    if routes.classify(chain, head_ref=head_ref, base=base, fork=False).kind != "ordinary":
        return None
    trusted = lifecycle.get(inputs.LIGHT_WORKFLOWS) if isinstance(lifecycle, Mapping) else None
    workflows = light.workflows_of(repo) or dispatch.names_of(trusted)
    if chain.is_long_lived(head_ref) or not workflows or not _required(lifecycle, base, row[8] or ()):
        return None
    columns = row[33:]
    review1 = review_columns.words(columns)[0]
    start = None if row[17] is None else Start(row[17], row[18], tuple(row[19] or ()), last=bool(row[32]))
    reopened = start is not None and row[31] is not True  # the start is of an earlier open cycle
    return Head(
        org_id=row[0],
        repo_id=row[1],
        number=int(row[2]),
        repo=str(repo),
        sha=str(sha),
        workflows=tuple(workflows),
        mirror=(int(mirrored), str(row[16])),
        kept=_kept(*row[21:25]),
        tries=int(row[25]),
        next_at=row[26],
        form=str(row[27] or CHECK_RUN),
        ident=row[28],
        review1=review1,
        carried=review1 == "clean" and row[10] is not True,
        conflict=bool(row[9]),
        held=row[11] == "held" and not review_columns.released(row[12], columns),
        start=None if reopened else start,
        earlier_start=row[18] if reopened else None,
        other_start=_may_have_run(row[20], row[30], len(workflows)),
        other_ran=_files(row[29]),
    )


def _may_have_run(ran_at: datetime | None, outcomes: Sequence[str] | None, workflows: int) -> datetime | None:
    """When the start of another head ran, None without one or for one that surely started no run."""
    if ran_at is None or Start(ran_at, ran_at, tuple(outcomes or ())).ran_nothing(workflows):
        return None
    return ran_at


def _files(paths: Iterable[str] | None) -> frozenset[str]:
    return frozenset(str(path).rsplit("/", 1)[-1] for path in paths or ())


def _left(row: Sequence[Any]) -> Head | None:
    """The head of a row of `BEHIND`."""
    if row[6] is None:
        return None
    return Head(
        org_id=row[0],
        repo_id=row[1],
        number=int(row[2]),
        repo=str(row[3]),
        sha=str(row[4]),
        workflows=tuple(row[5]),
        mirror=(int(row[6]), str(row[7])),
        kept=_kept(*row[8:12]),
        tries=int(row[12]),
        next_at=row[13],
        earlier_start=row[16],
        other_start=_may_have_run(row[17], row[18], len(row[5])),
        other_ran=_files(row[19]),
        form=str(row[20]),
        ident=row[21],
        left=True,
    )


def _chain(known: Mapping[str, routes.Chain], repo: str, alias: str | None) -> routes.Chain | None:
    return known.get(repo.lower()) or (None if alias is None else known.get(f"alias:{alias}"))


def _runs(connection: Any, heads: Sequence[Head]) -> dict[tuple[int, str], list[Run]]:
    """The runs of the light workflows on the heads, by repository in the mirror and commit (`_RUNS`)."""
    if not heads:
        return {}
    files = sorted({f".github/workflows/{name}" for head in heads for name in head.workflows})
    params = {
        "repos": [head.mirror[0] for head in heads],
        "heads": [head.sha for head in heads],
        "owners": [head.mirror[1] for head in heads],
        "files": files,
    }
    found: dict[tuple[int, str], list[Run]] = {}
    for repository, sha, ident, path, status, conclusion, created, event, attempt in connection.execute(_RUNS, params):
        run = Run(int(ident), str(path).rsplit("/", 1)[-1], str(status), conclusion, created, event, int(attempt))
        found.setdefault((int(repository), str(sha)), []).append(run)
    return found


def _led(connection: Any, heads: Sequence[Head]) -> list[Head]:
    """The heads, each one that is not `due` with who leads it (`_LEADS`)."""
    asked = [head for head in heads if not head.due]
    if not asked:
        return list(heads)
    params = {"repos": [head.repo_id for head in asked], "numbers": [head.number for head in asked]}
    found: dict[tuple[UUID, int], Lead] = {}
    for row in connection.execute(_LEADS, params):
        found[(row[0], int(row[1]))] = Lead(
            opened_at=row[2],
            task=row[3],
            mode=row[4],
            head=row[5],
            step=row[6],
            wait=row[7],
            job=row[8],
            ordered_at=None if row[9] is None else parse_time(row[9]),
            delivered_at=None if row[10] is None else parse_time(row[10]),
            person=row[11] is True,
            busy=row[12] == "working",
        )
    return [replace(head, lead=found.get((head.repo_id, head.number))) for head in heads]


def _read(pool: Any, now: datetime, known: Mapping[str, routes.Chain]) -> list[tuple[Head, list[Run]]]:
    """Every head that gets an entry with its runs, each commit of a repository once: two pull requests with one head
    share its entry, and the lower number names it. Each page is a transaction of its own."""
    found: dict[tuple[UUID, str], tuple[Head, list[Run]]] = {}
    after: tuple[UUID, int] = store.FIRST
    for _ in range(PAGES):
        params = {"policy": inputs.KEY, "repo": after[0], "number": after[1], "limit": PAGE, "skew": SKEW}
        params["tries"] = plan.LIMITED_TRIES
        with transaction(pool) as connection:
            rows = connection.execute(_HEADS, params).fetchall()
            heads = [head for row in rows if (head := _eligible(row, _chain(known, row[3], row[4]))) is not None]
            heads = _led(connection, heads)
            runs = _runs(connection, heads)
        for head in heads:
            found.setdefault((head.repo_id, head.sha), (head, runs.get((head.mirror[0], head.sha), [])))
        if len(rows) < PAGE:
            break
        after = (rows[-1][1], int(rows[-1][2]))
    for head, own in _past_heads(pool, now):
        found.setdefault((head.repo_id, head.sha), (head, own))
    return list(found.values())


def _past_heads(pool: Any, now: datetime) -> Iterator[tuple[Head, list[Run]]]:
    """The heads of `BEHIND` with their runs. A scan with more rows than `PAGES` pages goes on in the next pass after
    its last row (`_AFTER`) and begins anew once it reached its end, so every row is read again and again while it is
    there, however many others stay."""
    since = now - FOLLOW
    for statement in BEHIND:
        at, repo, number, sha = _AFTER.pop(statement, (since, *store.FIRST, ""))
        for _ in range(PAGES):
            params = {"since": since, "until": now - NO_RUN, "limit": PAGE, "missing": MISSING, "skew": SKEW}
            params |= {"at": max(at, since), "repo": repo, "number": number, "head": sha}
            page, behind = _behind(pool, statement, params)
            yield from behind
            if len(page) < PAGE:
                break
            at, repo, number, sha = page[-1][14], page[-1][1], int(page[-1][15]), str(page[-1][4])
        else:
            _AFTER[statement] = (at, repo, number, sha)


def _behind(
    pool: Any, statement: str, params: Mapping[str, Any]
) -> tuple[Sequence[Sequence[Any]], list[tuple[Head, list[Run]]]]:
    """The rows of a page of `BEHIND`, and their heads with their runs, in a transaction of its own."""
    with transaction(pool) as connection:
        rows = connection.execute(statement, params).fetchall()
        heads = [head for row in rows if (head := _left(row)) is not None]
        runs = _runs(connection, heads)
    return rows, [(head, runs.get((head.mirror[0], head.sha), [])) for head in heads]


def _orphan(pool: Any, head: Head) -> int | None:
    """GitHub's ID of the check run a creation without a usable answer made, from the mirror."""
    params = {"repository": head.mirror[0], "owner": head.mirror[1], "sha": head.sha, "name": CONTEXT}
    params |= {"app": display.app()[0], "repo": head.repo_id, "ended": False}
    with transaction(pool) as connection:
        row = connection.execute(checkrun.ORPHAN, params).fetchone()
    return None if row is None else int(row[0])


def _send(pool: Any, head: Head, entry: Entry, writer: Any) -> tuple[str, int | None]:
    """Post the entry in the form of its head: the outcome and GitHub's ID of the check run. A check run that waits or
    runs is changed; one that ended is followed by a new one."""
    org = str(head.org_id).lower()
    if head.status:
        return str(writer.post(org, head.repo, head.sha, entry)), None
    ident = None
    if head.kept is not None and head.kept.state == PENDING:
        ident = head.ident if head.ident is not None else _orphan(pool, head)
    outcome, made = writer.send(org, head.repo, ident, entry.body(head.sha))
    return str(outcome), made


def _keep(pool: Any, head: Head, entry: Entry, outcome: str, now: datetime, *, ident: int | None) -> None:
    """Store the posted entry, and when a failed one is tried again. One GitHub may have taken is stored as posted when
    it is the first of the head or says that a run goes: `desired` and `_LEFT` then follow what the page may show.
    Another one is not, so a head left behind whose last entry says "runs" is followed until its end is confirmed."""
    key = (head.repo_id, head.sha, head.org_id, head.number, list(head.workflows))
    said = (entry.state, entry.description, entry.url, entry.run_id, now, STATUS if head.status else CHECK_RUN, ident)
    with transaction(pool) as connection:
        if outcome == DONE:
            connection.execute(_POSTED, (*key, *said, 0, None, None))
            return
        wait = min(RETRY_FIRST * 2 ** min(head.tries, 10), RETRY_MAX)
        again = (head.tries + 1, now + wait, outcome)
        if outcome.startswith(UNCLEAR) and (head.kept is None or entry.runs):
            connection.execute(_POSTED, (*key, *said, *again))
        else:
            connection.execute(_FAILED, (*key, *again, list(GONE)))


def run_pass(
    pool: Any, now: datetime, writer: Any, *, origin: str, known: Mapping[str, routes.Chain]
) -> dict[str, int]:
    """One pass (module docstring): the count of each outcome of a write (`done`, `held:<code>`, `unclear:<code>`,
    `refused:<code>`, `rate_limited`), `later` for the entries beyond `POSTS`, `rebuilding` while the mirror is."""
    if not (writer.available() and writer.known()):
        return {}
    with transaction(pool) as connection:
        position = connection.execute(ci.POSITION).fetchone()
    if position is None or position[0]:
        return {"rebuilding": 1}
    due: list[tuple[Head, Entry]] = []
    for head, runs in _read(pool, now, known):
        if head.next_at is not None and head.next_at > now:
            continue
        org = str(head.org_id).lower()
        if org not in writer.organizations() or not writer.permits(org, head.repo):
            continue
        entry = desired(head, runs, now, prefix(origin, head.repo) + str(head.number))
        if entry is not None and entry.runs and head.status:
            continue  # a commit status never says that something runs
        # after a failed write GitHub may show what was sent, not the last entry kept: the current one is posted again
        if entry is not None and (entry != head.kept or head.tries > 0):
            due.append((head, entry))
    due.sort(key=lambda found: found[1].run_id is None)  # what runs or ended before what waits; the order else stays
    counted: dict[str, int] = {}
    for head, entry in due[:POSTS]:
        outcome, ident = _send(pool, head, entry, writer)
        counted[outcome] = counted.get(outcome, 0) + 1
        if outcome == RATE_LIMITED:
            break  # nothing else gets through now; the next pass tries again
        _keep(pool, head, entry, outcome, now, ident=ident)
        if outcome != DONE:
            LOG.error("prflow.ci_status repo=%s pr=%d head=%s: %s", head.repo, head.number, head.sha, outcome)
    if len(due) > POSTS:
        counted["later"] = len(due) - POSTS
    if counted:
        LOG.info("prflow.ci_status %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass where the hub starts the light checks (`prflow.dispatch`) and keeps the mirror of the runs."""
    from .jobs import chains  # noqa: PLC0415 - `jobs` imports this module

    switches = context.config.features
    starts = switches.enabled(HUB_PR_ORCHESTRATION) and switches.enabled(RECORDS_DECIDE)
    if not (starts and ci.enabled_in(switches)):
        return {}
    return run_pass(context.pool, context.clock(), WRITER[0], origin=context.config.public.origin, known=chains())


JOBS = (Job("prflow.ci_status", INTERVAL_SECONDS, sweep),)
