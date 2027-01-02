"""The facts and the driver state of the working mode `coordinator` (ADR-1417 section 2).

- `candidates`: the tasks with the mode on that are not closed, in turn by their IDs.
- `facts`: what the hub holds of the task's pull request - ADR-1137's central state (`hub.core_pull`, `hub.core_repo`,
  `hub.core_review`, `hub.core_pull_task`) - and of its newest main session (`hub.session`). The task's pull request is
  the highest number among the pull requests it opened (`created`) or names in its title; a task without one, or one
  whose pull request the hub does not keep (a repository its reader does not list), has no facts. While the switch
  `coordinator_review_carry` is on, the review comments decide and the hub's reader reads the public repository (no
  judgement comes otherwise), the facts name the runs an older clean review could carry over to the head
  (`carry.candidates`), and always whether the light checks have a run on the head (ADR-1468). While the records decide
  they name the runs `agent_hub.pulls.review_carry` still compares instead (ADR-2930).
  While the switch `coordinator_review1_scope` is on and the reader reads the repository, they name whether an earlier
  head has a clean Review 1, so the hub can scope Review 1 of the head (ADR-1476; also in a private repository). While
  the switch `coordinator_base_merge` is on, a conflicting head also has the files both sides changed from its fresh
  facts (`basemerge.taken`, ADR-1469), or is pending until they are built.
- `step`: one decision of one task in the caller's transaction: the mode's row of `hub.task_mode` is taken
  `FOR UPDATE SKIP LOCKED` (a row another transaction holds is decided by the next pass, nothing waits), the machine
  decides (`machine.decide`), a changed state is written to `driver_state` through the record's own writer
  (`agent_hub.modes.store.keep_hub_driver`), and a new step is audited `task.mode_driver {mode, step}` by the hub.
  The order of a decision keeps the global audit lock behind every read (ADR-1191 section 3): every pull request of the
  task is read and decided first, then the pass's one wake (`_one_wake`; a start audits its session), then the state's
  write and the audit rows of every pull request (`_rows`) last. The hub deletes nothing (E-66): the row's history
  keeps every earlier
  state (`hub.keep_row`). While the hub keeps no pull request of the task, the state names why (`start_reason_of`,
  auto-merge's reasons of a link without facts, with `read_failed` and `read_throttled` GitHub's error and the account's
  quota, E-88), and a new reason or code is audited `task.mode_driver {mode, step, reason, read_*?}`, so a task that
  stays in `start` says why (second live test of the mode, 2026-12-21); a changed time or count alone is no new row.
  Every new job is audited with its kind and head (`job`, `head`), also when it keeps the step (a new head that
  restarts `review_1`), and a job that stays unconfirmed for `supervision.rules.DELIVERY_BOUND` gets one row
  `undelivered` and is told to the device again (second live test of the mode, 2026-12-21), then at growing intervals
  without a further row (`machine.retold`, ADR-3370). One that waits for the end of the session's turn has one row
  `parked` instead, and its time begins with that end (ADR-4700).
- `hung`: while the hub leads, a turn without a sign of work for `machine.FIX_WAIT` counts as ended, and the wake
  replaces its session for the job that waits (`turn_hung`, ADR-4700); a pass also ends the review subagents that gave
  their verdict (`agent_hub.coordinator.given`).
- `wake`: a job no session takes - not delivered, while the task's newest main session ended at least ADR-1517's
  `GUARD_AFTER` ago or it has none (`gone`, read before the task's locks and once more under them; never for a closed
  task), or rests beside the
  job for `machine.TAKE_WAIT` (`untaken.replaced`) - starts a main session with ADR-1517's start
  (`agent_hub.openpulls.store.start_main`), audited `session_ended`; the next one for the same job waits longer
  (`machine.start_wait`). This closes the item "The hub starts a main session for a waiting job" of ADR-1417's "Later".
- A step that waits without a job, or whose job stale facts hide, names why (`machine.State.wait_reason`; in `checks`
  from `wait_of`, auto-merge's read reasons of facts the hub may not decide on), audited once per new reason or code as
  the reason of `start` is (item 6b of the second live test, 2026-12-21).
- Every other open pull request of the task (`others`) is decided in the same pass with its own state, kept in the
  driver state's `others` by `key_of`; its audit rows name its `number`. When a newer pull request becomes the task's,
  the state of the one before moves there, a closed one too, so it never starts over (the addendum "Every open pull
  request" of ADR-1417; before it the driver followed only the newest pull request). One seen for the first time is
  kept from the first decision that judges its head (`first_seen`); only the newest one gets new carry-over judgements
  and scopes, while those a kept state holds still count (`_facts_of`, `own`), and every writer of the newest one's
  state keeps `others` (`with_others`). A kept one that is merged or closed is decided once more - the machine's
  `closed`, audited with its number - and stays kept for `CLOSED_KEPT`, one with reviews carried over also longer, so
  these count for its merged head (`_closed`, `carry.covered`); of any other only its marker stays (`_marker`).
- One failing pull request stops no other of its task (`failing`, the addendum of that name of ADR-1417): what `step`
  does for one pull request is undone alone when it raises. That one keeps its old state, the others go on, and after
  `failing.LIMIT` failures in a row the class of the error is audited (`step_failed`) and shown (`nextstep`). A failure
  of what they share undoes the whole decision and is counted by itself (`failed`). A kept state the machine cannot
  read is given up after `failing.UNREAD_WAIT`, and the pull request goes on from `machine.rebuilt`.
- `delivered`: the device's outcome `delivered` of the jobs of one prompt (`agent_hub.notices.coordinator`), of any
  pull requests of the task.
- The triage of ADR-1467 (`checks_of`, `triage_of`): while the switch `coordinator_check_triage` is on
  (`src/agent_hub/features.json`), the checks of the head leave out the failures of an older head on it, and the runs
  the hub may re-run once reach the machine (`Facts.rerun`), with whether the hub's writer re-runs them itself or did
  (`_hub_reruns`); off, the facts are read as before.
- The light checks on push of ADR-1478 (`light_of`): while the switch `coordinator_light_on_push` is on, the light
  workflows of the repository and the head branch reach the machine (`Facts.light`, `Facts.branch`).
- The hand-back (ADR-1417 addendum "The hand-back", `hand_backs`): once the task's newest main session ended its turn
  or is gone, every open pull request the task takes part in (`involved`, its `hub.pr_involvement` rows in a working
  role) that the machine does not drive for it gets exactly one job `hand_back` naming why, kept in `others` under its
  opaque place (`hand_key`); ADR-1517's guard and the supervision then count the task as a normal one for it
  (`handed_back`). While the hub leads, a hand-back ends once the machine can drive the pull request (`_DRIVABLE`), and
  one nobody works on is ordered again where no guard does it (`_offered_back`, ADR-3398).
- A head without change (ADR-1417 addendum of 2026-12-22): the reader's count of the files of the pull request's diff
  against the merge base (`hub.core_pull.changed_files`) is 0 for exactly the current head (`changed_files_head`), so
  the machine orders no job of it (`Facts.unchanged`). Such a pull request is not taken over (`enrol`), and for a task
  in the mode the turn rules, ADR-1517's guard and the supervision are those of a task without the mode
  (`normal_turns`, `left_to_task`; addendum of 2026-12-24).
- An early stop (ADR-1417 addendum "An early stop no job continues"): a task without an open pull request with a change
  has the turn rules of a task without the mode (`normal_turns`), and while the early-stop check may still continue the
  resting session (`agent_hub.earlystop.store.pending`) its turn counts as not ended, so the next job waits for it
  (`continuing`).

`off` keeps the driver state and the machine no longer runs. An `on` after a person's `off` clears it
(`agent_hub.modes.store.switch_on`), so the machine starts over; after the hub's own `off` (`hub_leads_off`,
`chooser_left`) the machine goes on from it (`resumed`). Of the states several tasks keep of one pull request at its
present head the newest by its time counts (`_taken_from`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cached_property, partial
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import personwaits
from agent_hub.audit.chain import AuditRow, AuditRowInvalid, append_audits, validate_row
from agent_hub.autofix import store as autofix
from agent_hub.automerge import check_details, hubfacts, ignores, mergerules, reads, review_columns, visual_carry
from agent_hub.automerge.rules import checks
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app import display
from agent_hub.features import (
    COORDINATOR_CHECK_TRIAGE,
    COORDINATOR_LIGHT_ON_PUSH,
    COORDINATOR_REVIEW1_SCOPE,
    COORDINATOR_REVIEW_CARRY,
    RECORDS_DECIDE,
    WORK_THROUGH,
    Switches,
)
from agent_hub.modes import store as modes
from agent_hub.pulls import review_carry, review_source
from agent_hub.pulls.unchanged import unchanged
from agent_hub.records import hub_records, kinds
from agent_hub.records.lists import DECIDING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, audit_row, lock_task
from agent_hub.supervision.rules import DELIVERY_BOUND, READ_BOUND

from . import basemerge, failing, given, heavyqueue, hubleads, light, light_begun, machine, texts, untaken
from .failing import FAILED

LOG = logging.getLogger("agent_hub.coordinator")
Connection = psycopg.Connection[Any]
MODE = "coordinator"
TURN_ENDED = ("idle", "suspended")
"""The states of the task's newest main session in which its turn has ended."""
WORKING = "working"
"""The state of a session whose turn runs."""
ROW = (
    "SELECT tm.driver_state, t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason FROM hub.task_mode tm"
    " JOIN hub.task t ON t.id = tm.task_id WHERE tm.task_id = %s AND tm.mode = %s AND tm.state = 'on'"
    " AND t.state <> 'closed' FOR UPDATE OF tm SKIP LOCKED"
)
"""The mode's row of a task with its task, taken for one decision (module docstring, `step`); also the carry-over's
write (`agent_hub.coordinator.carry.keep`)."""
STEP_ROW = ROW.replace(" FROM hub.task_mode tm", f", {hubleads.on('t.wg_id')} FROM hub.task_mode tm", 1)
"""`ROW` with whether the hub leads the pull requests of the task's workgroup last (`hubleads`): `step` reads the
setting once per decision in the statement it runs anyway and passes it to every reader of the step (`leads`)."""
OTHERS = "others"
"""The key of the driver state that keeps the state of every other pull request of the task, open or `closed`, by
`key_of`, and every hand-back by `hand_key`."""
HANDED = "link:"
"""The prefix of a hand-back's key in the driver state's `others` (`hand_key`); a key of the machine's pull requests
(`key_of`) never starts with it."""


def handed_back(*, task: str, repo: str, repo_id: str, number: str) -> str:
    """The SQL condition that the task `task` handed the core pull request `(repo_id, number)` (its repository's name
    `repo`) back (SQL expressions of the outer query): a hand-back the task keeps (`hand_backs`) names it by the
    repository and number its state keeps, or by its place, which an involvement row of the pull request names in the
    clear (`hand_key`; also a row written after the hand-back). While it is kept the machine gives that pull request no
    job (`_PULLS`, `_WHY`), and ADR-1517's guard (its rule 2 and the listing of its notices) and the supervision
    (`facts.coordinator`) count the task as a normal one for it. Not a format string: `_braced` escapes it for one."""
    return (
        f"EXISTS (SELECT 1 FROM hub.task_mode hm CROSS JOIN LATERAL jsonb_each(coalesce(hm.driver_state -> '{OTHERS}',"
        f" '{{}}'::jsonb)) ho WHERE hm.task_id = {task} AND hm.mode = '{MODE}' AND hm.state = 'on'"
        f" AND left(ho.key, {len(HANDED)}) = '{HANDED}' AND ((ho.value ->> 'repo' = {repo}"
        f" AND ho.value ->> 'number' = ({number})::text) OR EXISTS (SELECT 1 FROM hub.core_pull_task hc"
        f" JOIN hub.pr_involvement hi ON hi.id = hc.id WHERE hc.repo_id = {repo_id} AND hc.number = {number}"
        f" AND ho.key = ('{HANDED}' || hi.epoch || ':' || hi.tag))))"
    )


def _braced(sql: str) -> str:
    """`sql` as a part of a format string (`_PULLS`, `_WHY`): its braces doubled."""
    return sql.replace("{", "{{").replace("}", "}}")


UNHANDED = " AND NOT " + handed_back(task="ct.task_id", repo="r.full_name", repo_id="ct.repo_id", number="ct.number")
"""The task's link `ct` (its repository `r`) names no pull request the task handed back (the addendum "The hand-back"):
the machine never decides one, also once the reader reads it or a title link of the task names it; every statement
that picks the task's pull request takes it (`_PULLS`, `_WHY`, `carry.TASK_PULL`)."""
_UNHANDED = _braced(UNHANDED)
"""`UNHANDED` for the format strings `_PULLS` and `_WHY`."""
_TASK_LINK = (
    "(ct.role = 'created' OR ct.source = 'title') AND r.full_name IS NOT NULL AND r.unlisted_at IS NULL"
    " AND r.coordinated"
)
"""A link `ct` of the task by which the machine drives its pull request (ADR-1417 section 2): `created` or by the title,
in a listed, coordinated repository `r` (`_PULLS`, `drives_open`)."""
SOLE = (
    " AND (p.state <> 'open' OR NOT EXISTS (SELECT 1 FROM hub.core_pull_task ot JOIN hub.task o ON o.id = ot.task_id"
    " JOIN hub.task_mode om ON om.task_id = ot.task_id WHERE ot.repo_id = ct.repo_id AND ot.number = ct.number"
    " AND ot.task_id <> ct.task_id AND (ot.role = 'created' OR ot.source = 'title') AND o.state <> 'closed'"
    f" AND om.mode = '{MODE}' AND om.state = 'on' AND (ot.task_id = p.responsible_task"
    " OR (p.responsible_task IS DISTINCT FROM ct.task_id AND ot.task_id > ct.task_id)) AND NOT "
    + handed_back(task="ot.task_id", repo="r.full_name", repo_id="ot.repo_id", number="ot.number")
    + "))"
)
"""One task alone drives the open pull request `p` of the link `ct`: of the tasks in the mode with a link of
`_TASK_LINK` that did not hand it back, the responsible one (`hub.core_pull.responsible_task`, by which auto-fix and
`enrol` choose too), else the newest. A closed pull request stays with every task that drove it (its carried runs)."""


_OWN = " AND (p.id IS NULL OR (true" + SOLE + "))"
"""`SOLE` where the hub may keep no row `p` of the pull request yet (`start_reason_of`): one another task drives gives
the task no reason of a read, it is not the task's (`not_tied`)."""


UNCHANGED = unchanged("p")
"""The head of the pull request `p` adds nothing to its base (`machine.Facts.unchanged`): the machine gives it no job
until the session's own next push."""


def left_to_task(*, task: str, repo: str, repo_id: str, number: str) -> str:
    """The SQL condition that the hub gives the open core pull request `(repo_id, number)` of the task `task` in the
    mode no job, so ADR-1517's guard (its rule 2 and the listing of its notices) and the supervision count the task as
    a normal one for it: the task handed it back (`handed_back`), or its head adds nothing to its base (`UNCHANGED`;
    ADR-1417 addendum "A draft without a change stands still for nobody"). The row's alias `lp` is no alias of an
    outer query, whose `p` the arguments may name. Not a format string."""
    return (
        f"({handed_back(task=task, repo=repo, repo_id=repo_id, number=number)} OR EXISTS (SELECT 1"
        f" FROM hub.core_pull lp WHERE lp.repo_id = {repo_id} AND lp.number = {number} AND {unchanged('lp')}))"
    )


def driven_by_other(*, task: str, repo: str, repo_id: str, number: str) -> str:
    """The SQL condition that the machine drives the open core pull request `(repo_id, number)` (its repository's name
    `repo`) for another task than `task`: an open task in the mode with a link of `_TASK_LINK` to it that the hub gives
    its jobs (`left_to_task`) - where there is one, `SOLE` lets one of them drive. The pull request then has its leader,
    whatever the mode of its responsible task says, so ADR-1517's guard (its rule 2 and the listing of its notices) and
    the supervision wake no session of `task` for it. The aliases are no aliases of an outer query. Not a format
    string."""
    kept = left_to_task(task="bt.task_id", repo=repo, repo_id=repo_id, number=number)
    return (
        "EXISTS (SELECT 1 FROM hub.core_pull_task bt JOIN hub.task b ON b.id = bt.task_id"
        f" JOIN hub.task_mode bm ON bm.task_id = bt.task_id AND bm.mode = '{MODE}' AND bm.state = 'on'"
        f" WHERE bt.repo_id = {repo_id} AND bt.number = {number} AND bt.task_id <> {task}"
        f" AND (bt.role = 'created' OR bt.source = 'title') AND b.state <> 'closed' AND NOT {kept})"
    )


def led(repo_id: str, number: str) -> str:
    """The SQL condition that the hub leads the core pull request `(repo_id, number)` (SQL expressions of the outer
    query): an open task in the mode, of a workgroup with the setting on (`hubleads`), has a link of `_TASK_LINK` to it
    that it did not hand back. Not a format string."""
    return (
        "EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id"
        " JOIN hub.task lt ON lt.id = ct.task_id JOIN hub.task_mode tm ON tm.task_id = ct.task_id"
        f" WHERE ct.repo_id = {repo_id} AND ct.number = {number} AND lt.state <> 'closed' AND tm.mode = '{MODE}'"
        f" AND tm.state = 'on' AND {hubleads.on('lt.wg_id')} AND {_TASK_LINK}{UNHANDED})"
    )


def drives_open(task: str, *, changed: bool = False) -> str:
    """The SQL condition that the machine drives an open pull request of the task `task` (an SQL expression of the outer
    query): a link of `_TASK_LINK` to an open pull request the hub keeps that the task did not hand back and drives
    alone (`SOLE`) - the rows `_OPEN` reads; with `changed` only one whose head is not known to add nothing to its base
    (`UNCHANGED`). Not a format string."""
    return (
        "EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
        f" AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id WHERE ct.task_id = {task} AND {_TASK_LINK}"
        f"{UNHANDED} AND p.state = 'open'{SOLE}{f' AND NOT {UNCHANGED}' if changed else ''})"
    )


_OPEN_PULL = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.repo_id = ct.repo_id"
    " AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    f" WHERE ct.task_id = %s AND {_TASK_LINK} AND p.state = 'open')"
)


def has_open_pull(connection: Connection, task_id: UUID) -> bool:
    """Whether the task has an open pull request of its own that the hub keeps (a link of `_TASK_LINK`), so no session
    switches the mode off (ADR-1417 addendum "A session leaves the mode on"). Unlike `drives_open` it also counts one
    the task handed back, one another task drives and one without a change yet: the order names every open one."""
    row = connection.execute(_OPEN_PULL, (task_id,)).fetchone()
    return row is not None and bool(row[0])


def normal_turns(task: str) -> str:
    """The SQL condition that the hub gives the task `task` in the mode the turn rules of a task without the mode
    (`turns.of`, the addenda "The hand-back" and "An early stop no job continues"): the machine drives no open pull
    request with a change for it (`drives_open`) - the task has no pull request, handed its pull requests back, has
    only closed ones or ones another task drives (`SOLE`), or its draft has no change yet -, so no job of the hub
    continues the task and an early turn end must be answered as for every task. While the machine drives one with a
    change, its next job continues the task and the mode's rules stay. Not a format string."""
    return f"NOT {drives_open(task, changed=True)}"


_PULLS = (
    "SELECT p.id, r.full_name, p.number, p.state, p.head_sha, p.draft, p.labels, coalesce(r.private, true),"
    " p.mergeable,"
    " coalesce(p.mergeable IS NOT NULL AND p.mergeable_head_sha = p.head_sha AND p.mergeable_current, false),"
    " p.repo_id, coalesce(f.checks_read, false), p.author,"
    # the inputs of auto-merge's own test whether its facts may be decided on (`hubfacts.fresh`), the facts with
    # whether a rule of the notice selects the repository now (`mergerules.NOTICE_OWED`, `hubfacts.evidence_owed`)
    " f.head_sha, "
    + mergerules.with_notice("f.facts", "f.repo_id")
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error,"
    " r.read_failure, p.head, p.base, p.changed_files, p.changed_files_head, p.review_decision,"
    # what the machine decides on without a fresh read of GitHub (machine docstring, point 4a)
    " coalesce(p.mergeable_head_sha = p.head_sha, false),"
    # what GitHub's deliveries say of the head, also while the reader is throttled (`Delivered`)
    " ARRAY(SELECT c.name FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
    " AND (c.kind = 'status' OR (c.kind = 'check_run' AND c.name = '" + light.STATUS + "'))),"
    " ARRAY(SELECT DISTINCT c.workflow FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
    " AND c.kind = 'check_run' AND c.conclusion IS DISTINCT FROM 'skipped'"
    # a run without a name counts only until the mirror tells its workflow by its check suite, or that it has none
    " AND (c.workflow <> '' OR NOT EXISTS (SELECT 1 FROM hub.gh_check_run g WHERE g.id = c.github_id"
    " AND g.owner = split_part(r.full_name, '/', 1) AND (g.app_slug <> 'github-actions' OR EXISTS (SELECT 1"
    " FROM hub.gh_workflow_run w WHERE w.repository_id = g.repository_id AND w.check_suite_id = g.suite_id"
    " AND w.owner = g.owner AND w.workflow_file IS NOT NULL))))),"
    " ARRAY(SELECT DISTINCT w.workflow_file FROM hub.gh_workflow_run w WHERE w.repository_id = r.github_id"
    " AND w.head_sha = p.head_sha AND w.owner = split_part(r.full_name, '/', 1)"
    " AND w.workflow_file IS NOT NULL AND w.conclusion IS DISTINCT FROM 'skipped'),"
    # whose writer re-runs a red head (`_hub_reruns`)
    " p.org_id,"
    # until when the facts prove what GitHub did not show (`machine.Facts.proven_at`)
    " f.proven_at"
    " FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE ct.task_id = %s AND "
    + _TASK_LINK
    + _UNHANDED
    + _braced(SOLE)
    + "{open} ORDER BY p.number DESC, p.read_at DESC"
)
"""The pull requests of the task the hub keeps, the newest first (`_PULL`, `_OPEN`), but those it handed back
(`_UNHANDED`) and those another task drives (`SOLE`)."""
_PULL = _PULLS.format(open="") + " LIMIT 1"
"""The task's pull request: the newest it opened or names (ADR-1417 section 2), the driver state's own."""
_OPEN = _PULLS.format(open=" AND p.state = 'open'")
"""The task's open pull requests: each one besides the newest is decided with its state kept in the driver state's
`others` (`others`, the addendum \"Every open pull request\"); a merged or closed one stays kept as `closed`
(`_closed`)."""


def checks_of(found: dict[str, Any] | None, triage: bool = False) -> str:
    """The checks of the head as auto-merge judges them (`hub.core_pull_facts`, ADR-1316 P5), `found` the facts only
    while auto-merge itself may decide on them (`hubfacts.fresh` and read checks; else None), never the raw rollup of
    `hub.core_pull.ci`: `failure` only when a check of the head is red (`red_checks`, the A38 verdicts left out),
    `success` only when every check ran and passed (`checks`) and the light checks of the trusted lifecycle have a run
    (`light_missing` false); everything else - pending checks, missing, stale or unread facts - is `pending`.
    With `triage` (the switch `coordinator_check_triage`, ADR-1467) `red_checks` and `checks` are those of the fact
    `triage`, which leaves out the failures of an older head on this head, where the build wrote it; a red head whose
    re-run waits for a workflow run still going (`going`) is `pending`.
    The check of the rows of the heavy runs is no light check (`rules.checks.LIGHT_ALONE`, ADR-3478): the head is judged
    without it, and its state is a fact of its own (`rules.checks.ROWS`). Where every other check passed, it is
    `machine.ROWS_OPEN` while that one is red or its runs are open, and `pending` while nobody judged the rows: a
    missing verdict asks for no run and proves none (`automerge.heavyrows`)."""
    if found is None:
        return "pending"
    judged = found.get("triage") if triage else None
    alone = found.get(checks.LIGHT_ALONE)
    if isinstance(judged, dict):
        # a red run that waits for its workflow run to end before its re-run is no red head yet (`going`, ADR-1467)
        red, state = judged.get("red") is True and judged.get("going") is not True, judged.get("checks")
    elif isinstance(alone, dict):
        red, state = alone.get("red") is True, alone.get("checks")
    else:
        red, state = found.get("red_checks") is True, found.get("checks")
    if red is True:
        return "failure"
    if state == "success" and found.get("light_missing") is False:
        words = {"success": "success", "failure": machine.ROWS_OPEN, checks.OPEN: machine.ROWS_OPEN}
        return words.get(checks.rows_state(found), "pending")
    return "pending"


_ROWS_NOW = (
    "SELECT j.task, r.full_name, p.number, p.head_sha, f.proven_at, coalesce(f.checks_read, false), f.head_sha, "
    + mergerules.with_notice("f.facts", "f.repo_id")
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure"
    " FROM unnest(%s::uuid[], %s::text[], %s::int[]) AS j(task, repo, number)"
    " JOIN hub.core_pull_task ct ON ct.task_id = j.task AND ct.number = j.number"
    " JOIN hub.core_repo r ON r.id = ct.repo_id AND r.full_name = j.repo"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
)
"""What `_facts_of` judges the checks of a head by, of the pull requests of the given tasks."""


def rows_waited(
    connection: Connection, jobs: Collection[tuple[UUID, machine.State]], now: datetime, *, triage: bool
) -> set[UUID]:
    """The IDs of those jobs for the rows of the heavy runs (`machine.rows_job`) of the tasks' states whose head waits
    for these rows alone by the facts the hub keeps at `now` (`checks_of`), and of those jobs `rerun` whose runs are all
    still red at the attempt the job names by these facts (`machine.stands`). The others of both are not listed, nor is
    one whose pull request has another head by now, whether its proof is still asked for or not. The next pass of the
    coordinator withdraws one whose head waits for anything else by fresh facts (`machine._rows_over`): a light check
    runs again or went red since, the verdict did not read, or the head moved; and it ends one `rerun` whose retry has
    shown (`machine._rerun_over`) and takes the runs that are red no more out of one of which a part is
    (`machine._renewed`). While the facts do not say it, the job stays as it is and is listed again once they do, after
    a pass that hid it only from the pass on that shows it (`machine.hidden`, `_rows`). One statement, and none without
    such a job; `triage` is the switch `coordinator_check_triage`."""
    asked = [(task, state, order) for task, state in jobs if (order := state.order) is not None and proved(order)]
    if not asked:
        return set()
    params = ([one[0] for one in asked], [one[1].repo for one in asked], [one[1].number for one in asked])
    found: dict[tuple[UUID, str, int, str], tuple[dict[str, Any] | None, datetime | None, datetime | None]] = {}
    for task, repo, number, head, proven, read, *built in connection.execute(_ROWS_NOW, params).fetchall():
        kept = built[1] if read and hubfacts.fresh((head, *built), now, repo=str(repo)) else None
        found[task, str(repo), int(number), str(head)] = (kept, proven, built[3])
    waits: set[UUID] = set()
    for task, state, order in asked:
        key = (task, str(state.repo), cast(int, state.number), order.head)
        if key not in found:
            continue  # the head moved since the pass: also a job that waits for no proof any more is for the old one
        facts, proven_at, built_at = found[key]
        ci, red, unread = checks_of(facts, triage), triage_of(facts, triage)[0], rerun_unread(facts, triage)
        if machine.rows_job(order):
            stands = ci == machine.ROWS_OPEN
        else:
            stands = machine.stands(order, ci, red, (proven_at, built_at), unread=unread)
        if stands:
            waits.add(order.id)
    return waits


def proved(order: machine.Order) -> bool:
    """The job `order` is listed only while the kept facts of its head still say what it asks for (`rows_waited`)."""
    return machine.rows_job(order) or order.kind == machine.RERUN


def light_of(built: dict[str, Any] | None, repo: str, switches: Switches | None) -> tuple[str, ...]:
    """The light workflows the session starts on push (ADR-1478): those of the repository (`light.workflows_of`) while
    the switch `coordinator_light_on_push` is on, unless the hub's last build of the pull request's facts, of any head,
    says it is a fork's (`fork` true: the head repository does not change with the head). Without a build, or one that
    does not tell, they are named too (amendment of 2026-12-23: the first head of a new pull request is mostly decided
    before auto-merge built its facts, and its first `review_1` job, the head's only one naming them, named none in the
    evidence run of #2149); the hub's check H4c admits the dispatch only for a task in the mode and an own branch of
    the repository itself, so a fork's branch is refused there, whatever this says."""
    if switches is None or not switches.enabled(COORDINATOR_LIGHT_ON_PUSH):
        return ()
    if built is not None and built.get("fork") is True:
        return ()
    return light.workflows_of(repo)


def triage_of(found: dict[str, Any] | None, triage: bool) -> tuple[machine.Runs, int]:
    """The runs the hub may re-run once and the number of failures of an older head it left out (ADR-1467): the fact
    `triage` of the usable facts with the switch on, else none."""
    judged = found.get("triage") if found is not None and triage else None
    if not isinstance(judged, dict):
        return (), 0
    return machine.runs_of(judged.get("rerun")), int(judged.get("stale") or 0)


def rerun_unread(found: dict[str, Any] | None, triage: bool) -> bool:
    """`machine.Facts.rerun_unread`: the fact `triage` of the usable facts says that it names no run only because a read
    failed (`checks.triage`, "Unread"). Facts of an older build do not say it: none of their runs is started again."""
    judged = found.get("triage") if found is not None and triage else None
    return isinstance(judged, dict) and judged.get("unread") is True


_REVIEWS = {
    records: "SELECT run, result, comment_id, at, model, model_read FROM hub.core_review v WHERE repo_id = %s"
    f" AND number = %s AND head_sha = %s AND {review_source.row(records)}"
    + (f" AND (SELECT {DECIDING} FROM hub.pull_record x WHERE x.id = v.record_id)" if records else "")
    + " ORDER BY run, at DESC, comment_id DESC, id DESC"
    for records in (False, True)
}
"""The review rows of the head, the newest of each run first (`reviews_of`, `review2_unread`), by the switch
`records_decide` (`review_source.row`): of the review records while on, of the A38 review comments while off; the rows
of the other source stay as history and count for nothing. Of the records only the one that decides its run is read, a
review of the head before one carried over to it (`records.lists.DECIDING`, each record by its primary key)."""


def review_rows(
    connection: Connection, head: tuple[UUID, int, str], built: Mapping[str, Any] | None, records: bool
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """The review rows of `head` (its repository, number and SHA, `_REVIEWS`) and, while the records decide, those the
    visual baseline carry of ADR-1525 keeps for it (`review_columns.CARRIED_REVIEWS`), read only where the newest facts
    `built` name such a carry; `counted_reviews` says which of the two counts."""
    rows = connection.execute(_REVIEWS[records], head).fetchall()
    if not records or not (built or {}).get(visual_carry.KEY):
        return rows, []
    return rows, connection.execute(review_columns.CARRIED_REVIEWS, head).fetchall()


def counted_reviews(
    rows: list[tuple[Any, ...]], carried: list[tuple[Any, ...]], model: str | None, fallback: str | None
) -> tuple[dict[int, machine.Review], bool]:
    """The reviews the head counts (`reviews_of`) of its own review `rows` and the `carried` ones (`review_rows`), and
    whether the model of its Review 2 is unread (`review2_unread`). A review of the head itself counts instead of a
    carried one, but for one case: a clean Review 2 whose model was read and does not count says nothing against the
    carried one, which then counts by its own model, as the review columns and so the merge read it. One with defects,
    or whose model nobody read yet, leaves the head without the carried one."""
    found = reviews_of(rows, model, fallback)
    own = {row[0] for row in rows}
    second = next((row for row in rows if row[0] == 2), None)
    if second is not None and 2 not in found and second[1] == machine.NO_DEFECT and second[5]:
        own.remove(2)
    kept = [row for row in carried if row[0] not in own]
    return {**reviews_of(kept, model, fallback), **found}, review2_unread(rows if 2 in own else kept, model)


def _reviews(
    connection: Connection, pull: Any, built: Mapping[str, Any] | None, records: bool
) -> tuple[dict[int, machine.Review], bool]:
    """`counted_reviews` of a pull request (a row of `_PULLS`); `built` its newest facts."""
    repo, number, base, repo_id = str(pull[1]), int(pull[2]), str(pull[23]), pull[10]
    rows, carried = review_rows(connection, (repo_id, number, str(pull[4])), built, records)
    seconds = [row for row in (*rows, *carried) if row[0] == 2]
    # the policy is read only for a head with a Review 2: most decisions have none yet
    model = texts.review2_model(repo, base) if seconds else None
    # ADR-1882 amendment of 2026-12-23: the base's model counts as well for a pull request whose task fell back, read
    # only while a Review 2 row names another model than the decided one
    named = model is not None and any(row[4] != model for row in seconds)
    fallback = review2_fallback_of(connection, repo, base, repo_id, number) if named else None
    return counted_reviews(rows, carried, model, fallback)


def review2_fallback_of(connection: Connection, repo: str, base: str, repo_id: UUID, number: int) -> str | None:
    """The base's `review2_model` where a Review 2 of it counts for the pull request beside the decided model: the
    preferred model is decided and one of the pull request's tasks fell back (ADR-1882 amendment of 2026-12-23,
    `agent_hub.agents.review2_fallback.for_pull`); None otherwise."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        fallback = policy.load().review2_fallback(repo, base)
    except ValueError:
        return None
    if fallback is None or not review2_fallback.for_pull(connection, repo_id, number):
        return None
    return fallback


def unstartable_model(connection: Connection, repo: str, base: str, repo_id: UUID, number: int) -> str | None:
    """The model the `review_2` job of the pull request names instead of the base's decision (ADR-1882 second amendment
    of 2026-12-23): the base's `review2_model` while the preferred model is decided and one of the pull request's tasks
    cannot start it at all (`agent_hub.agents.review2_fallback.unstartable_pulls`); None otherwise, and the job names
    the base's decision (`texts.review2_model`)."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area
    from agent_hub.automerge.rules import policy  # noqa: PLC0415 - the policy module reads the GitHub app's errors

    try:
        fallback = policy.load().review2_fallback(repo, base)
    except ValueError:
        return None
    if fallback is None:
        return None
    named = review2_fallback.unstartable_pulls(connection, [(repo_id, number)]).get((repo_id, number))
    return fallback if named == fallback else None


def reviews_of(
    rows: list[tuple[Any, ...]], model: str | None, fallback: str | None = None
) -> dict[int, machine.Review]:
    """The review of each run the head counts (`_REVIEWS` rows, the newest of each run first): the newest comment of the
    run; for Review 2, where the approval policy names its model for the base (`model`, `texts.review2_model`,
    ADR-1882), only while that newest one is invalid or names the model - a newest valid Review 2 of another model (or
    of lanes that name none alike) leaves the head without a Review 2, never an older one in its place, as the guard
    and auto-merge choose it (ADR-1153 decision 3, `automerge.rules.review._counted`). So the machine orders Review 2
    again with the model its job names (second live test of 2026-12-21: an Opus Review 2 moved the machine on where
    develop requires `claude-fable-5-2`)."""
    found: dict[int, machine.Review] = {}
    seen: set[int] = set()
    for run, result, comment_id, at, named, *_read in rows:
        if run in seen:
            continue
        seen.add(run)
        # `fallback`: the base's model, which counts as well for a pull request whose task fell back (ADR-1882
        # amendment of 2026-12-23, `review2_fallback_of`)
        if (
            run == 2
            and model is not None
            and result != machine.INVALID
            and named != model
            and (fallback is None or named != fallback)
        ):
            continue  # the newest Review 2 names another model: none counts
        found[run] = machine.Review(result=result, comment_id=comment_id, at=at)
    return found


def review2_unread(rows: list[tuple[Any, ...]], model: str | None) -> bool:
    """The newest Review 2 row of the head is valid and was written before its model was read
    (`hub.core_review.model_read` false, migration `20261221172108_core_review_model`), while the policy names a model:
    whether it counts (`reviews_of`) is unknown until the reader reads the pull request once more
    (`agent_hub.pulls.reader`), so the machine holds the decision instead of ordering Review 2 on data not read yet
    (`machine.Facts.review2_unread`; Review 1 of #1947 on e087fb9)."""
    newest = next((row for row in rows if row[0] == 2), None)
    return model is not None and newest is not None and newest[1] != machine.INVALID and not newest[5]


@dataclass
class Count:
    """How many pull requests' facts the steps of a pass read, and how many tasks they decided: those whose row a step
    took, without one that failed (`jobs._step` takes it back) (`agent_hub.coordinator.passes`)."""

    pulls: int = 0
    tasks: int = 0


class Once:
    """What one step reads of its task, not of one of its pull requests: every read runs once, however many pull
    requests of the task ask for it (`step`). `count` counts the pull requests whose facts it read."""

    def __init__(self, count: Count | None = None) -> None:
        self.count = Count() if count is None else count
        self._kept: dict[tuple[Any, ...], Any] = {}

    def __call__[T](self, read: Callable[..., T], connection: Connection, *args: Any) -> T:
        """The answer of `read(connection, *args)`, the one of its first call with these arguments."""
        key = (read, *args)
        if key not in self._kept:
            self._kept[key] = read(connection, *args)
        return cast(T, self._kept[key])


Newest = tuple[Any, ...] | None
"""The task's newest main session as ADR-1517's guard reads it (`openpulls.store._NEWEST`): its ID, state, device and
the time of its newest transition; None without one."""


def newest_main(connection: Connection, task_id: UUID) -> Newest:
    """The task's newest main session (`Newest`)."""
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - the contexts area imports the pull request areas

    row = connection.execute(openpulls._NEWEST, (task_id,)).fetchone()
    # the columns after these four are the guard's own ("Waiting"), and the readers here unpack exactly four
    return None if row is None else cast(tuple[Any, ...], row[:4])


def gone(newest: Newest, now: datetime) -> bool:
    """No session can take a job (`wake`): the task has no main session, or its newest one ended (`stopped`, `failed`;
    not `stopping`) at least ADR-1517's `GUARD_AFTER` ago - so HOT-51 and the conflict watch start their own attempts
    first, and a person who just stopped the session can still act."""
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - as `newest_main`

    if newest is None:
        return True
    return newest[1] in openpulls.ENDED and (newest[3] is None or newest[3] <= now - openpulls.GUARD_AFTER)


_OWN_SIGN = (
    "SELECT greatest(s.active_at, (SELECT u.updated_at FROM hub.usage_counter u WHERE u.session_id = s.id)) <= %s"
    " FROM hub.session s WHERE s.id = %s"
)
"""The session changed its state and made a model request last before a time (`hung`): two rows by their keys."""
_NO_SIGN = (
    "SELECT NOT {interrupted} AND NOT {holds}"
    " AND EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = s.device_id AND p.disconnected_at IS NULL"
    " AND p.last_heartbeat_at > %s AND p.connected_at <= %s)"
    " AND NOT EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id"
    " AND o.state IN ('accepted', 'executing'))"
    " AND NOT EXISTS (SELECT 1 FROM hub.session c WHERE c.task_id = s.task_id AND c.depth > 0"
    " AND (c.state <> ALL(%s) OR c.active_at > %s))"
    " AND NOT EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id"
    " AND (o.created_at > %s OR o.finished_at > %s))"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_task l WHERE l.task_id = s.task_id AND l.at > %s)"
    " FROM hub.session s WHERE s.id = %s"
)
"""Nothing of the session's task shows work since a time (`hung`), through the indexes `operation_task_running`,
`session_task`, `operation_task` and `core_pull_task_task`; read only for a session without a sign of its own."""


def hung(connection: Connection, newest: Newest, now: datetime) -> bool:
    """The turn of the main session `newest` shows no sign of work for `machine.FIX_WAIT` (ADR-4700): the session is
    `working`, and since then neither it nor a subagent changed its state, it made no model request, and no operation
    and no push of the task began or ended. A turn that waits never counts: for an operation that has not ended, a test
    run among them, for a subagent that runs or waits for a device, or for a quota (`watchdog.HOLDS_SQL`). Nor does one
    whose device has not been connected for `DELIVERY_BOUND`: what it did may not have reached the hub yet, and the
    failover moves the session of a lost device."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler and the sessions
    from agent_hub.sessions.derive import INTERRUPTED_SQL  # noqa: PLC0415 - as above

    if newest is None or newest[1] != WORKING or newest[2] is None:
        return False
    since, session = now - machine.FIX_WAIT, newest[0]
    own = connection.execute(_OWN_SIGN, (since, session)).fetchone()
    if own is None or not own[0]:
        return False
    steady = now - DELIVERY_BOUND
    row = connection.execute(
        _NO_SIGN.format(interrupted=INTERRUPTED_SQL, holds=watchdog.HOLDS_SQL),
        ([], steady, steady, list(QUIET), since, since, since, since, session),
    ).fetchone()
    return row is not None and bool(row[0])


def _at_rest(newest: Newest) -> Newest:
    """The main session whose turn hangs (`hung`) as one that rests since its newest change, as the machine reads it."""
    return None if newest is None else (newest[0], TURN_ENDED[0], *newest[2:])


def _judged_main(
    connection: Connection, task_id: UUID, now: datetime, *, leads: bool, once: Once
) -> tuple[Newest, bool]:
    """The task's newest main session as the machine reads it, and whether its turn hangs: while the hub leads
    (`leads`) such a turn counts as ended (`hung`, `_at_rest`). Both are read `once` in a step."""
    newest = once(newest_main, connection, task_id)
    hangs = leads and once(hung, connection, newest, now)
    return (_at_rest(newest) if hangs else newest), hangs


QUIET = ("idle", "suspended", "stopped", "failed")
"""The states of a subagent session that runs nothing now (`helpers_of`): its turn ended, or the session did."""
_HELPERS = (
    "SELECT max(s.created_at) FILTER (WHERE s.state <> ALL(%s)), max(tr.at) FROM hub.session s"
    " LEFT JOIN LATERAL (SELECT max(t.at) AS at FROM hub.session_transition t WHERE t.session_id = s.id) tr ON true"
    " WHERE s.task_id = %s AND s.depth > 0"
)
"""When the newest running subagent of the task was created, and the newest state change of any of its subagents
(`helpers_of`), through the index `session_task`."""


def helpers_of(connection: Connection, task_id: UUID) -> tuple[datetime | None, datetime | None]:
    """The task's subagents as the machine reads them (`machine.Facts.helper_busy_since`, `helper_quiet_since`;
    machine docstring, "A review that runs or ended"): when the newest one that runs was created (None: none runs), and
    the newest state change of any of them (None: the task has none)."""
    row = connection.execute(_HELPERS, (list(QUIET), task_id)).fetchone()
    if row is None:
        return None, None
    return cast(datetime | None, row[0]), cast(datetime | None, row[1])


_OPERATING = "SELECT EXISTS (SELECT 1 FROM hub.operation WHERE task_id = %s AND state = ANY(%s))"
"""An operation of the task has not ended: the pending states of ADR-1517's guard (`openpulls.store._BUSY`)."""


def operating(connection: Connection, task_id: UUID) -> bool:
    """Whether an operation of the task is `accepted` or `executing` (`openpulls.store.PENDING_OPERATIONS`): the
    session works on its job although no session runs, for example a `test.run` of the review, and
    the platform wakes it when the operation ends (`machine.Facts.operating`, Review 2 of #2414)."""
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - as `newest_main`

    row = connection.execute(_OPERATING, (task_id, list(openpulls.PENDING_OPERATIONS))).fetchone()
    return bool(row is not None and row[0])


CHECK_RUNS = (
    "SELECT coalesce(bool_or(status <> 'completed' AND NOT (status = 'queued' AND starts_with(name, '"
    + display.OWN_PREFIX
    + "'))), false), max(completed_at) FROM hub.core_check"
    " WHERE repo_id = {repo} AND head_sha = {head} AND kind = 'check_run'"
)
"""The check runs of one head (`_CHECKING`); `nextstep` reads them for the heads of a page. A check of the platform's CI
controller (`display.OWN_PREFIX`) that is only queued is no work that goes on: it may wait for the very review or push
the machine would hold back for it, as its `pending` status did."""
_CHECKING = CHECK_RUNS.format(repo="%s", head="%s")
"""Whether a check run of the head has not ended, and when the newest one ended, through the unique key `(repo_id,
head_sha, kind, workflow, name)` (`checking`). A commit status is no run: nothing works while it is pending."""


def checking(connection: Connection, repo_id: UUID, head: str) -> dict[str, Any]:
    """The check runs of the head as the machine reads them (`machine.Facts.checking`, `checked_at`)."""
    running, ended = cast(tuple[bool, datetime | None], connection.execute(_CHECKING, (repo_id, head)).fetchone())
    return {"checking": running, "checked_at": ended}


def continuing(connection: Connection, newest: Newest, switches: Switches | None, now: datetime) -> bool:
    """Whether the early-stop check may still continue the task's resting main session `newest`
    (`agent_hub.earlystop.store.pending`; only while its switch `work_through` is on): the session's own work goes on
    first, so the machine counts its turn as not ended and orders the head's next job after it. The device is listed a
    job before a continuation, so without this wait a job ordered in the seconds before the decision would leave the
    work unfinished."""
    from agent_hub.earlystop import store as earlystop  # noqa: PLC0415 - the early-stop check reads this module

    if newest is None or newest[1] != "idle" or switches is None or not switches.enabled(WORK_THROUGH):
        return False
    return bool(earlystop.pending(connection, [cast(UUID, newest[0])], now))


_LEADING = (
    f"SELECT tm.driver_state, r.full_name, p.number, p.head_sha, {UNCHANGED}, {hubleads.on('lt.wg_id')}"
    " FROM hub.task_mode tm JOIN hub.task lt ON lt.id = tm.task_id"
    " JOIN hub.core_pull_task ct ON ct.task_id = tm.task_id"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    f" WHERE p.id = %s AND tm.mode = '{MODE}' AND tm.state = 'on' AND lt.state <> 'closed' AND {_TASK_LINK}{UNHANDED}"
    " ORDER BY (tm.task_id = p.responsible_task) IS TRUE DESC, tm.task_id DESC LIMIT 1"
)
"""The task the machine drives exactly this pull request for, by the rule of `SOLE`: of the open tasks in the mode the
responsible one, else the newest. Its driver state, the pull request's name and head, whether the machine gives it no
conflict job now, since its head has no change, and whether the hub leads the pull requests of the task's workgroup
(`hubleads`; `leading`)."""


def leading(connection: Connection, pull_id: UUID) -> bool:
    """Whether auto-fix leaves the conflict of the pull request (`hub.core_pull.id`) to the machine (`_LEADING`,
    `agent_hub.autofix.store`, one statement), whichever task the machine drives it for: it need not be the responsible
    one, which may be out of the mode. While the hub leads the pull requests of the driving task's workgroup: the
    machine orders it for the task, or it was ordered on this head already (`machine.conflict_ordered`) - never a
    second time, whatever the machine's question says since; a head the machine gives no conflict job - without a
    change, or asked about for a reason a conflict does not end (`machine.asks_on`) - stays auto-fix's. Whatever the
    setting says since: a conflict the machine ordered on this very head while the hub led
    (`machine.conflict_ordered_led`), so switching the setting off never brings a second order of it. Every other
    conflict of a workgroup whose setting is off, and every one of a task whose mode is off or that the hub never led,
    stays auto-fix's, as before - but for a job a session still works on (`still_fixing`)."""
    row = connection.execute(_LEADING, (pull_id,)).fetchone()
    if row is None:
        return False
    stored, repo, number, head, idle, leads = row
    states = [stored or {}, ((stored or {}).get(OTHERS) or {}).get(key_of(repo, number)) or {}]
    kept = [
        state for state in states if (state.get("repo"), state.get("number"), state.get("head")) == (repo, number, head)
    ]
    if not leads:
        return any(machine.conflict_ordered_led(state) for state in kept)
    if any(machine.conflict_ordered(state) for state in kept):
        return True
    return not idle and not any(machine.asks_on(state) for state in kept)


_LEFT_CONFLICTS = (
    "SELECT s.state FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " CROSS JOIN LATERAL (SELECT tm.driver_state FROM (SELECT DISTINCT ct.task_id FROM hub.core_pull_task ct"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number) l JOIN hub.task lt ON lt.id = l.task_id"
    f" JOIN hub.task_mode tm ON tm.task_id = l.task_id AND tm.mode = '{MODE}'"
    " WHERE tm.state = 'off' OR lt.state = 'closed' OFFSET 0) tm"
    " CROSS JOIN LATERAL (SELECT CASE WHEN tm.driver_state ->> 'repo' = r.full_name"
    f" AND tm.driver_state ->> 'number' = p.number::text THEN tm.driver_state - '{OTHERS}'"
    f" ELSE tm.driver_state -> '{OTHERS}' -> (r.full_name || '#' || p.number) END AS state) s"
    " WHERE p.id = %s AND s.state -> 'order' ->> 'head' = p.head_sha"
    f" AND s.state -> 'order' ->> 'kind' = '{machine.CONFLICT}' AND s.state -> 'order' ->> 'delivered_at' IS NOT NULL"
)
"""The states with a delivered conflict job for exactly the present head of the pull request that tasks out of the
machine (mode off, or closed) keep (`still_fixing`), by the index `core_pull_task_pull` and the key of the mode. `OFFSET
0` keeps the planner from unpacking the driver state of a task that is still in the machine."""
_ON_CONFLICT = (
    "SELECT s.state, GREATEST(s.wait_until, s.github_wait_until, s.retry_wait_until),"
    " (SELECT max(t.at) FROM hub.session_transition t WHERE t.session_id = s.id),"
    " EXISTS (SELECT 1 " + autofix._TURN_ENDS.format(session="s.id", handed="%(given)s") + "),"
    " EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id"
    " AND (o.state = ANY(%(pending)s) OR o.finished_at > %(settled)s))"
    " OR EXISTS (SELECT 1 FROM hub.session c WHERE c.task_id = s.task_id AND c.depth > 0 AND c.state <> ALL(%(quiet)s))"
    " FROM hub.session s WHERE s.id = %(session)s"
)
"""What the session of a delivered conflict job does (`_on_conflict`): its state, until when it waits, its newest state
change, whether the job's turn ended, and whether an operation or a subagent of its task runs or an operation just
ended; by the keys of the session and the indexes `operation_task` and `session_task`."""


def still_fixing(connection: Connection, pull_id: UUID, now: datetime) -> bool:
    """Whether a session may still work on a conflict job of the pull request's present head that the machine gave it
    before the mode of its task went off or the task was closed (ADR-1417 addendum "The way back"): auto-fix then orders
    no second fix beside it (`agent_hub.autofix.store._led`). A job no session got counts for nothing."""
    kept = [failing.readable(row[0]) for row in connection.execute(_LEFT_CONFLICTS, (pull_id,)).fetchall()]
    orders = [state.order for state in kept if state is not None and state.order is not None]
    return any(_on_conflict(connection, order, now) for order in orders)


def _on_conflict(connection: Connection, order: machine.Order, now: datetime) -> bool:
    """Whether the session of the delivered conflict job may still work on it. Never once the session ended, and never
    `machine.CHECKS_WAIT` after the delivery. While its turn, an operation or a subagent runs, or it waits for a known
    time, it may; so it may for `DELIVERY_BOUND` after an operation ended, within which the hub reads the head a push
    wrote. Else it may not once the job's turn ended, and where the hub saw no such turn only within the machine's own
    bound for a job nobody works on (`machine.again_at`)."""
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - as `newest_main`
    from agent_hub.sessions.prompts import PLATFORM_TURN  # noqa: PLC0415 - as `delivered`

    began = order.delivered_at
    if began is None or order.session_id is None or now >= began + machine.CHECKS_WAIT:
        return False
    asked = {
        "session": order.session_id,
        "given": max(order.at, began - timedelta(seconds=autofix.TURN_SKEW_S)),
        "ended": ["idle"],  # a suspended session goes on with its turn, so only the bound ends it
        "reason": PLATFORM_TURN,
        "skew": 0,
        "pending": list(openpulls.PENDING_OPERATIONS),
        "settled": max(began, now - DELIVERY_BOUND),
        "quiet": list(QUIET),
    }
    row = connection.execute(_ON_CONFLICT, asked).fetchone()
    if row is None or row[0] in openpulls.ENDED:
        return False
    state, waits, changed, ended, busy = row
    if state not in TURN_ENDED or busy or (waits is not None and waits > now):
        return True
    return not ended and now < machine.again_at(began, order.rested, (changed,))


WRITING_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts")
"""The links of a session to a pull request whose head it wrote (`hub.core_pull_task.role`)."""
_WORK = (
    "SELECT o.session_id, o.created_at, CASE WHEN o.state = ANY(%(pending)s) THEN NULL ELSE o.finished_at END, o.type,"
    " o.id FROM hub.operation o"
    " WHERE o.task_id = %(task)s AND (o.state = ANY(%(pending)s) OR o.finished_at >= %(since)s)"
)
"""The operations of the task that have not ended (NULL) or ended since `since`, through the index `operation_task`."""
_SUBAGENTS = (
    "SELECT s.id, s.created_at, s.state <> ALL(%s), COALESCE(s.agent_profile->>'name' = 'review', false),"
    " (SELECT max(t.at) FROM hub.session_transition t WHERE t.session_id = s.id),"
    " s.state = 'requested' AND s.device_id IS NULL, s.first_working_at, s.parent_session_id"
    " FROM hub.session s WHERE s.task_id = %s AND s.depth > 0"
)
"""The subagents of the task, whether each runs, whether its profile is `review`, its newest state change, whether it
waits for a device, when it began to work and the session that started it, through `session_task`. All of them are read,
so a review started by a review is known from these rows alone (`_subagents`)."""
_REFUSED = (
    "SELECT o.session_id, o.created_at FROM hub.operation o WHERE o.task_id = %s AND o.created_at >= %s"
    " AND o.type = 'subagent.request' AND o.state = 'denied' AND o.error_code = 'limit_exceeded'"
    " ORDER BY o.created_at DESC, o.id DESC LIMIT 20"
)
"""The newest requests for a subagent a limit refused (`operations.register.TASK_LIVE_REFUSAL`), through the index
`operation_task`."""
HEAD_WRITES = ("github.push", "github.rebase", "github.create_pull_request")
"""The operations that write a head and leave no link before they end."""
ELSEWHERE = ""
"""The work of a subagent that is no review and has written no pull request yet: it holds none (`Touches.on`)."""
LINKS_MAX = 1000
"""The most links of a task one read of `_WRITTEN` takes; a read that reached it may miss earlier ones (`_cut`)."""
LINKS = (
    "SELECT ct.session_id, r.full_name, ct.number, ct.at FROM hub.core_pull_task ct"
    " JOIN hub.core_repo r ON r.id = ct.repo_id WHERE ct.task_id = {task} AND ct.role = ANY({roles})"
    f" ORDER BY ct.at DESC, ct.id DESC LIMIT {LINKS_MAX}"
)
"""The newest links of one task (`_WRITTEN`); `nextstep` reads them for the tasks of a page."""
_WRITTEN = LINKS.format(task="%s", roles="%s")
"""The pull requests the task's sessions wrote to, the newest first, through the index `core_pull_task_task`."""
READING_ROLES = ("read", "reviewed")
"""The links of a session to a pull request it read or gave a review of: they tell what a review without a job works on
(`Touches.every`), never what a session writes."""


@dataclass(frozen=True)
class Touch:
    """A session turned to a pull request (`key_of`): it wrote its head, or the hub gave it a job of it (`job`),
    which may ask for a review subagent without the profile `review` (`plain`, `texts.answers`). A job handed into a
    running turn (`mid`, `machine.Order.mid`) turns the session to nothing: it hands the job over and goes on with the
    pull request it wrote."""

    session: UUID | None
    pull: str | None
    """None: one of several the hub cannot tell apart (`_last`)."""
    at: datetime
    job: bool = False
    plain: bool = False
    mid: bool = False
    asks: bool = True
    """The job asks for a review; false for one of another kind."""
    awaits: bool = False
    """The step of its pull request waits for a review, whatever the kind of the job: one for a red check may have left
    the review running (`machine._review`)."""
    second: bool = False
    """The review its pull request waits for is Review 2, which starts only after the result of Review 1."""

    @property
    def review(self) -> bool:
        """A review is the result the pull request waits for, not a new head."""
        return self.asks or self.awaits


@dataclass(frozen=True)
class Work:
    """The task's work that can still change one pull request (`work_on`; the fields of `machine.Facts`)."""

    operating: bool = False
    operated_at: datetime | None = None
    helping: bool = False
    """A subagent among it runs, whatever it does."""
    busy_since: datetime | None = None
    """When the newest running review subagent among it was created."""
    quiet_since: datetime | None = None
    """The newest state change of its subagents, and of the main session while that works on the pull request."""
    rested_since: datetime | None = None
    """As `quiet_since`, without the changes of subagents the hub ties to no pull request: in a task where something
    always runs they would begin the growing time of a delivered job (`machine._idle`) again and again (ADR-4700)."""
    writing: bool = False
    """A subagent that wrote the pull request runs and does not only wait for a result of its head (`CHECK_WAITS`)."""
    testing: bool = False
    """The main session only waits for a result of the pushed head: a test run or its checks it started after the newest
    push to the pull request has not ended (`CHECK_WAITS`). The wait of another session says nothing of its own work."""
    reviewing_since: datetime | None = None
    """As `busy_since`, without a review the hub ties to no pull request."""
    review_waits: bool = False
    """The review `_newest_review` names waits for a device (`machine.Facts.review_waits`)."""
    review_began: datetime | None = None
    """When it began to work, else when it was created."""
    review_created: datetime | None = None
    """When it was created (`machine.Facts.review_created`)."""
    review_refused: datetime | None = None
    """When a limit refused the newest request for a subagent of the pull request, unless a review was created since.
    Never a request of a review subagent (`Touches.reviewer`): that review runs."""
    own_review_since: datetime | None = None
    """As `busy_since`, only of the reviews of the head the session started itself (`Working.own_review`)."""
    wrote_at: datetime | None = None
    """The newest `AUTHOR_WRITES` operation of the main session: its end, or its start while it runs; or the end of a
    subagent that wrote no pull request (`building`), whose work the session may still put into the head."""
    building: bool = False
    """A subagent of the task runs that is no review and wrote no pull request yet (`ELSEWHERE`): it may build a head,
    and only its push would tell which."""
    may_work: bool = False
    """Work the delivered job of the pull request began, though it wrote no head of it yet (`_may_work`)."""
    may_until: datetime | None = None
    """Until when that work counts once it ended; None while it runs, and without any."""
    untied: bool = False
    """What runs of `operating`, `helping` and `busy_since` is only work the hub can tie to no pull request."""
    lost: bool = False
    """The delivered job of the pull request was lost with its session (`_lost`)."""
    lost_at: datetime | None = None
    """From when it counts as lost while nothing changes; None while something may still answer it."""
    starting: bool = False
    """The main session that took the place of the one with that job has not begun its first turn (`_starting`)."""


CHECK_WAITS = ("test.run", "github.get_checks")
"""The operations by which the author of a pushed head only waits for a result of it (`Work.testing`, `writing`)."""
AUTHOR_WRITES = ("github.commit", "github.merge_base", "github.push", "github.rebase")
"""The operations that show that a session still builds a head (`Work.wrote_at`): the only sign of it the hub sees,
since the files a session edits stay on its device."""


@dataclass(frozen=True)
class Subagent:
    """A subagent session of the task: when it was created, whether it runs, whether its profile is `review`, its newest
    state change, whether it waits for a device, when it began to work, and whether it is a review another review
    subagent started (`lane`): then it is a part of that review, never one of its own."""

    at: datetime
    runs: bool
    reviews: bool
    moved: datetime | None = None
    waits: bool = False
    worked: datetime | None = None
    lane: bool = False

    @property
    def unread_until(self) -> datetime:
        """Until when a review that read no pull request yet may be of any head (ADR-3486 point 10): it reads its pull
        request first, so `DELIVERY_BOUND` after its first turn. Before that turn it can read nothing: while it waits
        for a device, `machine.REVIEW_WAIT` after its creation, and once it has one `DELIVERY_BOUND` after its newest
        state change, never past that longest wait."""
        if self.worked is not None:
            return self.worked + DELIVERY_BOUND
        longest = self.at + machine.REVIEW_WAIT
        return longest if self.waits else min((self.moved or self.at) + DELIVERY_BOUND, longest)


class Touches:
    """The touches of a task and its subagents, sorted once, so that each question is one search (`on`)."""

    def __init__(
        self,
        touches: list[Touch],
        subagents: Mapping[UUID, Subagent],
        read: Mapping[UUID, set[str]] | None = None,
        cut: datetime | None = None,
    ) -> None:
        """`read` the pull requests each session read or reviewed (`READING_ROLES`), only of sessions whose reads are
        all known; `cut` the time before which writes may be missing among the touches (`_cut`)."""
        self._read = read or {}
        self._from = cut
        self._all = sorted(touches, key=_at)
        self.jobs = [touch for touch in self._all if touch.job]
        self._own: dict[UUID | None, list[Touch]] = {}
        for touch in self._all:
            if not touch.mid:
                self._own.setdefault(touch.session, []).append(touch)
        self._subagents = subagents
        self._mains = [touch for touch in self._all if touch.session not in subagents]
        self._reviews = sorted(found.at for found in subagents.values() if found.reviews and not found.lane)
        self.pushed: dict[str | None, datetime] = {}
        """The newest write of each pull request."""
        for touch in self._all:
            if not touch.job:
                self.pushed[touch.pull] = touch.at

    def on(self, session: UUID, at: datetime | None) -> str | None:
        """The pull request (`key_of`) `session` works on at `at` (None: now): the one it wrote or got a job of last
        until then. A subagent that did neither: a review (`reviews`) works on the job that was the task's newest turn
        to a pull request when the subagent was created - one without the profile on the job that asked for it
        (`_asked`), one with it on none that did not ask for it (`_unasked`) -, any other one on nothing the hub knows
        as a head (`ELSEWHERE`), since only a push makes it one.
        Else the hub cannot tell (None): `every` then asks what a review
        read. Nor can it where a write that decides may be missing (`cut`): for a review created until then, and for
        what the main session did last before it."""
        own = _last(self._own.get(session, []), at)
        if own is not None and (self._from is None or own.at >= self._from):
            return own.pull
        subagent = self._subagents.get(session)
        if subagent is not None and not self.reviews(session):
            return ELSEWHERE
        if self._from is not None and (subagent is None or subagent.at <= self._from):
            return None
        if subagent is not None and not subagent.reviews:
            return cast(Touch, self._asked(subagent)).pull
        newest = _last(self._all, at if subagent is None else subagent.at)
        if newest is None or not newest.job or (newest.mid and newest.session == session):
            return None  # a job handed into a turn of `session` itself turned it to nothing
        return None if subagent is not None and self._unasked(newest, subagent) else newest.pull

    def _unasked(self, job: Touch, review: Subagent) -> bool:
        """Whether the task's newest job `job` did not ask for `review`: it asks for none, another review started after
        it before this one, or a review started this one (`Subagent.lane`)."""
        first = bisect_right(self._reviews, job.at)
        return review.lane or not job.asks or (first < len(self._reviews) and self._reviews[first] < review.at)

    def own_review(self, session: UUID) -> bool:
        """Whether the subagent `session` is a review no job of the hub asked for: the session started it itself (topic
        `mode-coordinator`). Not one of several jobs the hub cannot tell apart (`_last`), nor one from before the time
        writes may be missing (`cut`), nor one a review started for itself (`Subagent.lane`)."""
        subagent = self._subagents[session]
        if not subagent.reviews or subagent.lane or (self._from is not None and subagent.at <= self._from):
            return False
        newest = _last(self._all, subagent.at)
        if newest is None or not newest.job:
            return True
        return newest.pull is not None and self._unasked(newest, subagent)

    def among(self, session: UUID, pull: str) -> bool:
        """Whether `session` works on one of several jobs the hub cannot tell apart (`_last`), one of them of `pull`."""
        own = self._own.get(session, [])
        newest = _last(own, None)
        if newest is None or newest.pull is not None:
            return False
        since = newest.at - DELIVERY_BOUND
        return any(touch.job and touch.pull == pull and touch.at >= since for touch in own)

    def every(self, session: UUID, at: datetime | None) -> list[str | None]:
        """The pull requests the work of `session` at `at` counts for: the one of `on`, or, for a review no job ties to
        one, each it read or reviewed (ADR-3364). A device registers only the first read of each pull request, so the
        newest read does not tell which one it reviews; one it has not read yet does not count. [None]: the hub cannot
        tell, also because reads of it may be missing (`working_of`), so its work counts for every pull request."""
        pull = self.on(session, at)
        if pull is None and session in self._subagents:
            return [*sorted(self._read.get(session, ()))] or [None]
        return [pull]

    def reviews(self, session: UUID) -> bool:
        """Whether the subagent `session` is a review: its profile is `review`, or it wrote no head and was created
        when the task was asked for a review by a job that names no profile (`_asked`)."""
        subagent = self._subagents[session]
        return subagent.reviews or (session not in self._own and self._asked(subagent) is not None)

    def reviewer(self, session: UUID) -> bool:
        """Whether `session` is a subagent of the task and a review (`reviews`), never its main session."""
        return session in self._subagents and self.reviews(session)

    def fixes(self, session: UUID | None, pull: str) -> bool:
        """Whether `session` is a subagent without a head of its own yet, no review, and was created while the delivered
        job of `pull` was the main session's newest turn to a pull request: it was started for that job."""
        subagent = None if session is None else self._subagents.get(session)
        if subagent is None or self.on(cast(UUID, session), None) != ELSEWHERE:
            return False
        newest = _last(self._mains, subagent.at)
        return newest is not None and newest.job and newest.pull == pull

    def may_fix(self, session: UUID | None, pull: str) -> datetime | None:
        """Until when `session` may be the fix of the delivered job of `pull` though another job was the main session's
        newest turn when it was created (`fixes`): a subagent without a head of its own yet, no review, created after
        that job, which waits for no review (`Touch.review`; every other one counts, also the question `machine.ASK`)
        and began no subagent of its own the hub knows (`_begun`). The hub gives the jobs of several pull requests in
        one prompt or shortly one after the other, and only a push tells which one a subagent is for, so it holds each
        of them: a second fix beside a running one is worse than a late one. It does so for `machine.FIX_WAIT` after
        the delivery, so no job is held without an end. None when it is not."""
        subagent = None if session is None else self._subagents.get(session)
        if subagent is None or self.on(cast(UUID, session), None) != ELSEWHERE:
            return None
        newest = _last(self._mains, subagent.at)
        if newest is None or not newest.job or newest.pull == pull or pull in self._begun:
            return None
        job = next((touch for touch in reversed(self.jobs) if touch.pull == pull), None)
        if job is None or job.review or subagent.at <= job.at:
            return None
        return job.at + machine.FIX_WAIT

    @cached_property
    def _begun(self) -> frozenset[str]:
        """The pull requests whose delivered job surely began a subagent that is no review: it was created while that
        job was the main session's newest turn, and wrote no other pull request."""
        found = set()
        for session, subagent in self._subagents.items():
            newest = _last(self._mains, subagent.at)
            if newest is None or not newest.job or newest.pull is None or self.reviews(session):
                continue
            if self.on(session, None) in (ELSEWHERE, newest.pull):
                found.add(newest.pull)
        return frozenset(found)

    def _asked(self, subagent: Subagent) -> Touch | None:
        """The review job that names no profile (`Touch.plain`) and was the main session's newest turn to a pull request
        when `subagent` was created, None without one. What another subagent wrote in between is not that session's
        turn: the job is still the one it starts a subagent for."""
        newest = _last(self._mains, subagent.at)
        return newest if newest is not None and newest.plain else None


def _at(touch: Touch) -> datetime:
    return touch.at


def _last(touches: list[Touch], at: datetime | None) -> Touch | None:
    """The newest of the sorted `touches` until `at` (None: now). A job given within `DELIVERY_BOUND` of a job of
    another pull request - in one prompt, or while the turn on the other one still ran - names none of them
    (`Touch.pull` None): what the session starts then may be for either."""
    until = len(touches) if at is None else bisect_right(touches, at, key=_at)
    if not until:
        return None
    newest = touches[until - 1]
    since = bisect_left(touches, newest.at - DELIVERY_BOUND, hi=until, key=_at)
    if newest.job and any(touch.job and touch.pull != newest.pull for touch in touches[since:until]):
        return replace(newest, pull=None)
    return newest


def _cut(links: list[tuple[Any, ...]]) -> datetime | None:
    """The time of the oldest of the `links` (rows of `_WRITTEN`) when the read reached `LINKS_MAX`: links until then
    may be missing, so all that a subagent did is known only when it was created later. None: all links are there."""
    return cast(datetime, links[-1][3]) if len(links) >= LINKS_MAX else None


def _given(stored: dict[str, Any] | None) -> list[Touch]:
    """The delivered jobs of the driver state `stored`, of every pull request of the task; one that cannot be read is
    left out, so it stops no other (`failing`)."""
    found = []
    for state in (stored or {}, *((stored or {}).get(OTHERS) or {}).values()):
        order = state.get("order") if isinstance(state, dict) else None
        if order and state.get("repo") and state.get("number"):
            with suppress(*_UNREADABLE):
                found += _touch(state, order)
    return found


_UNREADABLE = (AttributeError, LookupError, TypeError, ValueError)
"""What a part of a kept state raises that is not in its form."""


def _touch(state: dict[str, Any], order: dict[str, Any]) -> list[Touch]:
    """The job `order` of the kept `state` as what its session turned to, none while it is not delivered."""
    if not order.get("delivered_at"):
        return []
    session = None if order.get("session_id") is None else UUID(order["session_id"])
    repo, base = str(state["repo"]), order.get("base")
    plain = order["kind"] == machine.REVIEW_2 and not order.get("records") and not texts.answers(2, repo, base)
    pull, at = key_of(repo, int(state["number"])), parse_time(order["delivered_at"])
    runs = (machine.REVIEW_1, machine.REVIEW_2)
    asks, awaits, mid = order["kind"] in runs, state.get("step") in runs, order.get("mid") is True
    second = (state["step"] if awaits else order["kind"]) == machine.REVIEW_2
    return [Touch(session, pull, at, job=True, plain=plain, mid=mid, asks=asks, awaits=awaits, second=second)]


def _taken(stored: dict[str, Any] | None) -> dict[str, tuple[UUID, datetime]]:
    """`machine.State.taken` of every pull request of the task in the driver state `stored`; one that cannot be read is
    left out (`_given`)."""
    found = {}
    for value in (stored or {}, *((stored or {}).get(OTHERS) or {}).values()):
        if isinstance(value, dict) and value.get("taken") and value.get("repo") and value.get("number"):
            with suppress(*_UNREADABLE):
                session, at = value["taken"]
                found[key_of(str(value["repo"]), int(value["number"]))] = (UUID(session), parse_time(at))
    return found


@dataclass(frozen=True)
class Item:
    """An operation (`ended` None: not ended) or a subagent (`subagent`; whether it is a review, `reviews`) of the
    task, and the pull request it works on (None: the hub cannot tell); one item for each of several
    (`Touches.every`). `subagent` is also the subagent whose operation it is when `began`, the start of an operation, is
    set. `id` names the operation or the subagent, `kind` the operation's type."""

    pull: str | None
    ended: datetime | None = None
    subagent: Subagent | None = None
    reviews: bool = False
    began: datetime | None = None
    waits: bool = False
    """An operation of `CHECK_WAITS` that has not ended and started after the newest push to the pull request."""
    session: UUID | None = None
    """The session that works: the subagent, or whoever started the operation."""
    id: UUID | None = None
    """The operation, or the subagent's session."""
    kind: str | None = None
    """The type of the operation."""


@dataclass(frozen=True)
class Working:
    """The work of a task (`working_of`): its items, what its sessions turned to, when it was read, and the session and
    the time of the job of each pull request that began a turn no pass saw end yet (`machine.State.taken`)."""

    items: list[Item]
    touches: Touches
    now: datetime
    taken: Mapping[str, tuple[UUID, datetime]] = field(default_factory=dict)
    refused: Sequence[tuple[UUID, datetime]] = ()
    """The requests for a subagent a limit refused within `machine.REVIEW_WAIT` and `DELIVERY_BOUND`, the newest first:
    who asked, when."""

    def mixed(self, session: UUID, pull: str) -> bool:
        """Whether the running turn of `session` may be on `pull` although `Touches.on` does not say so: it began with
        several jobs (`Touches.among`), or with a job of `pull` that another one took the place of since."""
        return self.touches.among(session, pull) or self.taken.get(pull, (None,))[0] == session

    def fixing(self, pull: str) -> list[Item]:
        """The subagents started for the delivered job of `pull` that wrote no head yet (`Touches.fixes`), or that may
        have been (`may_fix`), and their operations."""
        return [
            item
            for item in self.items
            if item.pull == ELSEWHERE and (self.touches.fixes(item.session, pull) or self.may_fix(item, pull))
        ]

    def may_fix(self, item: Item, pull: str) -> bool:
        """Whether `item` is the work of a subagent that may be for the job of `pull` now (`Touches.may_fix`)."""
        bound = self.touches.may_fix(item.session, pull)
        return bound is not None and self.now <= bound

    def turned(self, pull: str, main: Newest) -> bool:
        """Whether the running turn of the task's main session may be on `pull`: the hub ties it there or to nothing,
        it began with a job of `pull` (`mixed`), or such a job was handed into it (`Touch.mid`)."""
        if main is None or main[1] in QUIET:
            return False
        if self.touches.on(main[0], None) in (None, pull) or self.mixed(main[0], pull):
            return True
        began = main[3]
        return began is not None and any(job.mid and job.pull == pull and job.at >= began for job in self.touches.jobs)

    def own_review(self, item: Item, pull: str) -> bool:
        """Whether `item` is a running review of the head of `pull` that the session started itself
        (`Touches.own_review`), created since the newest push to `pull`. One that read no pull request yet may be of any
        head, until `Subagent.unread_until`: also while it waits for a device, so no second one takes its place."""
        review, pushed = item.subagent, self.touches.pushed.get(pull)
        if item.began is not None or review is None or not review.runs or pushed is None or review.at < pushed:
            return False
        mine = item.pull == pull or (item.pull is None and self.now <= review.unread_until)
        return mine and self.touches.own_review(cast(UUID, item.session))


def _subagents(connection: Connection, task_id: UUID) -> dict[UUID, Subagent]:
    """The subagents of the task (`_SUBAGENTS`); the parent of each `lane` is among them."""
    rows = connection.execute(_SUBAGENTS, (list(QUIET), task_id)).fetchall()
    asked = {row[0] for row in rows if row[3]}
    return {
        ident: Subagent(at, runs, reviews, moved, waits=waits, worked=worked, lane=reviews and parent in asked)
        for ident, at, runs, reviews, moved, waits, worked, parent in rows
    }


def working_of(connection: Connection, task_id: UUID, now: datetime) -> Working:
    """The operations and subagents of the task, each with its pull request (`attributed`), read only while the hub
    leads and once for all of the task's pull requests together (`Once`)."""
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - as `newest_main`

    subagents = _subagents(connection, task_id)
    pending = list(openpulls.PENDING_OPERATIONS)
    operations = connection.execute(
        _WORK, {"task": task_id, "pending": pending, "since": now - DELIVERY_BOUND}
    ).fetchall()
    written = connection.execute(_WRITTEN, (task_id, list(WRITING_ROLES))).fetchall()
    driver = connection.execute(
        "SELECT driver_state FROM hub.task_mode WHERE task_id = %s AND mode = %s", (task_id, MODE)
    ).fetchone()
    links: list[tuple[Any, ...]] = []
    if any(subagent.reviews for subagent in subagents.values()):
        links = connection.execute(_WRITTEN, (task_id, list(READING_ROLES))).fetchall()
    # the longest wait counts from the delivery, and the session may ask only at the end of `DELIVERY_BOUND` after it
    refused = connection.execute(_REFUSED, (task_id, now - machine.REVIEW_WAIT - DELIVERY_BOUND)).fetchall()
    found = attributed(subagents, operations, written, links, None if driver is None else driver[0], now=now)
    return replace(found, refused=[(row[0], row[1]) for row in refused])


def attributed(
    subagents: Mapping[UUID, Subagent],
    operations: Sequence[tuple[Any, ...]],
    written: list[tuple[Any, ...]],
    links: list[tuple[Any, ...]],
    stored: dict[str, Any] | None,
    *,
    now: datetime,
) -> Working:
    """The work of a task from the rows of its `operations` (`_WORK`), of what its sessions `written` (`WRITING_ROLES`)
    and of what they read (`links`, `READING_ROLES`), and its driver state `stored`. The parameters of an operation are
    sealed for the hub, so a test run names no pull request: it belongs to the one its session worked on when it started
    (`Touches.every`). A write of a head that runs may go to any pull request. A read of links that reached its bound is
    never taken for complete: the reads of a review whose earlier links may be missing are left out, so it holds every
    pull request."""
    found = [Touch(session, key_of(str(repo), int(number)), at) for session, repo, number, at in written]
    cuts = [cut for cut in (_cut(written), _cut(links)) if cut is not None]
    known = {session for session, subagent in subagents.items() if all(subagent.at > cut for cut in cuts)}
    read: dict[UUID, set[str]] = {}
    for session, repo, number, _when in links:
        if session in known:
            read.setdefault(session, set()).add(key_of(str(repo), int(number)))
    touches = Touches(found + _given(stored), subagents, read, _cut(written))
    items = [
        Item(pull, subagent=subagent, reviews=touches.reviews(session), session=session, id=session)
        for session, subagent in subagents.items()
        for pull in touches.every(session, None)
    ]
    pushed = touches.pushed
    for session, at, ended, kind, ident in operations:
        unknown = ended is None and kind in HEAD_WRITES
        helper = subagents.get(session)
        for pull in [None] if unknown else touches.every(session, at):
            waits = ended is None and kind in CHECK_WAITS and pull in pushed and at >= pushed[pull]
            work = Item(pull, ended=ended, subagent=helper, began=at, waits=waits, session=session, id=ident, kind=kind)
            items.append(work)
    return Working(items, touches, now, _taken(stored))


def _newest_review(tied: Sequence[Subagent], untied: Sequence[Subagent], reviewed: datetime | None) -> Subagent | None:
    """The review the facts name as one that waits for a device or works (`Work.review_waits`): the newest one `tied` to
    the pull request, else the newest the hub can tie to none (`untied`), never a `lane`, which is a part of its review.
    With a result of Review 1 (`reviewed`, its time) one created after it goes before every older one: an older one is a
    Review 1 left over, which would hide the Review 2 that waits."""
    asked = [[review for review in found if not review.lane] for found in (tied, untied)]
    later = [[review for review in found if reviewed is not None and review.at > reviewed] for found in asked]
    first = next((found for found in (*later, *asked) if found), asked[0])
    return max(first, key=lambda review: review.at, default=None)


def work_on(
    working: Working,
    pull: str,
    main: Newest = None,
    worked: datetime | None = None,
    reviewed: datetime | None = None,
) -> Work:
    """The work of the task that can still change the head of `pull` (`key_of`) or reviews it; `main` the task's newest
    main session, `worked` when that one first worked (`first_worked`), `reviewed` the time of the result of the head's
    Review 1, None without one. Work the hub can tie to no pull request
    - also the running turn of a session it can tie to none - only keeps a job a session has from counting as ended or
    left (`operating`, `helping`, `busy_since`, `quiet_since`), while its session was not lost (`_lost`); it
    never holds the first job of a head (`writing`, `reviewing_since`: only work tied to `pull`; ADR-3486), but for a
    review the session just started itself (`own_review_since`), nor, once it is all that runs (`untied`), the repeat of
    a delivered fix, conflict or ask job, whose growing time the changes of such a subagent do not begin again either
    (`rested_since`, ADR-4700). Which review waits for a device `_newest_review` says."""
    here = [item for item in working.items if item.pull is None or item.pull == pull]
    helping = [item for item in here if item.began is None and item.subagent is not None]
    running = [item for item in helping if item.pull is not None and cast(Subagent, item.subagent).runs]
    ends = [item.ended for item in here if item.began is not None]
    tied_ends = [item.ended for item in here if item.began is not None and item.pull is not None]
    helpers = [(cast(Subagent, item.subagent), item.reviews) for item in helping]
    moved = [helper.moved for helper, _reviews in helpers]
    rested = [cast(Subagent, item.subagent).moved for item in helping if item.pull is not None]
    waiting = {item.session for item in here if item.waits and item.pull is not None}
    unsure = False
    if main is not None:
        on = working.touches.on(main[0], None)
        unsure = on is None and main[1] not in QUIET
        if on in (None, pull):
            moved.append(main[3])
            rested.append(main[3])
    may_work, may_until = _may_work(working, pull, main)
    lost_at = _lost(working, pull, main, worked, reviewed)
    tied = [cast(Subagent, item.subagent) for item in running if item.reviews]
    untied = [cast(Subagent, item.subagent) for item in helping if item.reviews and item.pull is None]
    review = _newest_review(tied, [helper for helper in untied if helper.runs], reviewed)
    # a review that was refused a subagent of its own runs itself: only a refusal of the review's start is no try
    starts = [(session, at) for session, at in working.refused if not working.touches.reviewer(session)]
    refused = next((at for session, at in starts if working.touches.on(session, at) in (None, pull)), None)
    if refused is not None and any(reviews and helper.at > refused for helper, reviews in helpers):
        refused = None  # a later request started a review
    own = [cast(Subagent, item.subagent).at for item in helping if working.own_review(item, pull)]
    author = None if main is None else main[0]
    writes = [item for item in here if item.began is not None and item.kind in AUTHOR_WRITES and item.session == author]
    wrote = [item.ended or cast(datetime, item.began) for item in writes]
    # subagents that wrote no pull request: the hub cannot tell whether they build this head
    unpushed = [item.subagent for item in working.items if item.began is None and item.pull == ELSEWHERE]
    builders = [helper for helper in unpushed if helper is not None]
    wrote += [helper.moved for helper in builders if helper.moved is not None and not helper.runs]
    return Work(
        review_waits=review is not None and review.waits,
        review_began=None if review is None else review.worked or review.at,
        review_created=None if review is None else review.at,
        review_refused=refused,
        own_review_since=max(own, default=None),
        wrote_at=max(wrote, default=None),
        building=any(helper.runs for helper in builders),
        writing=any(not item.reviews and item.session not in waiting for item in running),
        testing=main is not None and main[0] in waiting,
        reviewing_since=max((cast(Subagent, item.subagent).at for item in running if item.reviews), default=None),
        operating=None in ends or unsure,
        operated_at=max((ended for ended in tied_ends if ended is not None), default=None),
        untied=not (running or None in tied_ends or unsure)
        and (None in ends or any(helper.runs for helper, _reviews in helpers)),
        helping=any(helper.runs for helper, _reviews in helpers),
        busy_since=max((helper.at for helper, reviews in helpers if reviews and helper.runs), default=None),
        quiet_since=max((at for at in moved if at is not None), default=None),
        rested_since=max((at for at in rested if at is not None), default=None),
        may_work=may_work,
        may_until=may_until,
        lost=lost_at is not None and working.now > lost_at,
        lost_at=lost_at,
        starting=_starting(working, pull, main, worked),
    )


_FIRST_WORKED = "SELECT first_working_at FROM hub.session WHERE id = %s"
"""When a session first worked, by its key (`first_worked`)."""


def first_worked(connection: Connection, session: UUID) -> datetime | None:
    """When the hub received the first `working` of the session; None while it never worked."""
    row = connection.execute(_FIRST_WORKED, (session,)).fetchone()
    return None if row is None else cast(datetime | None, row[0])


def _worked(connection: Connection, working: Working, main: Newest, once: Once) -> datetime | None:
    """`first_worked` of the newest main session, read only where a job went to a session before it (`_lost`)."""
    if main is None or all(job.session in (None, main[0]) for job in working.touches.jobs):
        return None
    return once(first_worked, connection, main[0])


def _taken_over(working: Working, pull: str, main: Newest) -> Touch | None:
    """The delivered job of `pull` that went to a main session `main` took the place of since; None for every other."""
    job = next((touch for touch in reversed(working.touches.jobs) if touch.pull == pull), None)
    if job is None or job.session is None or main is None or main[0] == job.session:
        return None
    return job


def _starting(working: Working, pull: str, main: Newest, worked: datetime | None) -> bool:
    """`main` took the place of the session with the delivered job of `pull` and has not begun its first turn
    (`worked`), nor ended without one: its `DELIVERY_BOUND` to go on with the job has not begun (`_lost`)."""
    return worked is None and main is not None and main[1] not in QUIET and _taken_over(working, pull, main) is not None


def _lost(
    working: Working, pull: str, main: Newest, worked: datetime | None, reviewed: datetime | None
) -> datetime | None:
    """From when the delivered job of `pull` counts as lost with its session (ADR-4700 point 10): it went to a main
    session `main` took the place of since. `main` may go on with what it took over, so the job is left to it for
    `DELIVERY_BOUND` of its first turn (`worked`; of its rest, where it never had one), and so it is to what may answer
    the job (`_answers`) while that runs and as long after it as it holds the job (`_holds_until`). None for every other
    job, while such work runs, while `main` still starts (`_starting`), and for a job that writes the head while a turn
    of `main` may be on it. Other work of the task counts for nothing here: in a task where something always runs a lost
    review came again only after `machine.REVIEW_WAIT`. `reviewed` is the time of the result of Review 1 (`work_on`)."""
    job = _taken_over(working, pull, main)
    if job is None or main is None:
        return None
    rests = main[1] in QUIET
    began = worked or (main[3] if rests else None)
    if began is None:
        return None
    until = max(job.at, began) + DELIVERY_BOUND
    if not job.review and not rests:
        on = working.touches.on(main[0], None)
        if on == pull or (on is None and main[3] is not None and main[3] <= until):
            return None
    ends = [until]
    before = reviewed if job.second else None
    for item in working.items:
        if before is not None and item.subagent is not None and item.subagent.at <= before:
            continue  # the head's Review 1, whose subagent may run on after its result, is no Review 2
        if not _answers(working, item, job, pull, until):
            continue
        helper = item.subagent
        if item.began is None and helper is not None:
            runs, end = helper.runs, helper.moved
        else:
            runs, end = item.ended is None, item.ended
        if runs:
            return None
        if end is not None:
            ends.append(_holds_until(working, item, pull, end))
    return max(ends)


def _holds_until(working: Working, item: Item, pull: str, end: datetime) -> datetime:
    """Until when the work `item`, which ended at `end`, still holds the delivered job of `pull`: for `DELIVERY_BOUND`,
    and where it may as well have been for another job never past the bound of that (`Touches.may_fix`), after which it
    holds nothing."""
    bound = working.touches.may_fix(item.session, pull)
    return end + DELIVERY_BOUND if bound is None else min(end + DELIVERY_BOUND, bound)


def _answers(working: Working, item: Item, job: Touch, pull: str, until: datetime) -> bool:
    """Whether `item` may bring the result of the job `job` of `pull` its session no longer can (`_lost`). While the
    pull request waits for a review (`Touch.review`): a review, or an operation of one, that the hub ties to `pull`, or
    that it can tie to none and that was created until `until` - a later one is for a job the session of today got. Any
    other job: all work the hub ties to `pull`, but the operations of the session that ended, a subagent started for
    the job (`Touches.fixes`), and one that may have been, whenever it was created, as long as its bound lasts
    (`Working.may_fix`): another job may have begun it, but only its push tells."""
    if item.subagent is None:
        return not job.review and item.pull == pull and item.session != job.session
    if job.review:
        if not working.touches.reviews(cast(UUID, item.session)):
            return False
        return item.pull == pull or (item.pull is None and item.subagent.at <= until)
    if item.pull == pull or working.touches.fixes(item.session, pull):
        return True
    return working.may_fix(item, pull)


def _may_work(working: Working, pull: str, main: Newest) -> tuple[bool, datetime | None]:
    """Whether the delivered job of `pull` began work that `work_on` does not tie to it (ADR-3364 as amended by
    ADR-4700), and until when once it ended (`Work.may_until`). Only a push tells what a session writes, so the hub
    ties such work to its pull request by the job: the running turn that got it (`Working.turned`), and a subagent
    started for it with its operations (`Working.fixing`), while they go on and `DELIVERY_BOUND` after their end; one
    that may as well be for another job the session got counts no longer than its bound (`Touches.may_fix`). Work
    of another pull request never counts, nor any the hub can tie to neither: a job a session dropped would wait up to
    `machine.CHECKS_WAIT` in a task where something always runs."""
    if all(touch.pull != pull for touch in working.touches.jobs):
        return False, None
    if working.turned(pull, main):
        return True, None
    ends: list[datetime] = []
    for item in working.fixing(pull):
        helper = cast(Subagent, item.subagent)
        if item.began is not None:
            runs, end = item.ended is None, item.ended
        else:
            runs, end = helper.runs, helper.moved
        if runs:
            return True, None
        if end is not None:
            ends.append(_holds_until(working, item, pull, end))
    until = max(ends, default=None)
    return (False, None) if until is None or until < working.now else (True, until)


def timed_out_of(
    connection: Connection, repo_id: UUID, head: str, base: str, found: dict[str, Any] | None
) -> tuple[int, ...]:
    """The red check runs of the head that only their time limit or a proven failure of a runner or of GitHub ended
    (`machine.Facts.timed_out`), from the usable facts of a red head (`agent_hub.prflow.facts.time_limited`); none
    without them."""
    from agent_hub.prflow.facts import time_limited  # noqa: PLC0415 - the flow reads the coordinator's light checks

    return () if found is None else time_limited(connection, repo_id, head, base, found)


@dataclass(frozen=True)
class Stepped:
    """One decision: the new step, and the device to tell of a new job (None: no new job, or no session runs)."""

    step: str
    device: UUID | None


_CANDIDATES = (
    "SELECT tm.task_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id WHERE tm.mode = %s"
    " AND tm.state = 'on' AND t.state <> 'closed' AND tm.task_id > %s ORDER BY tm.task_id LIMIT %s"
)
FIRST = UUID(int=0)


def candidates(connection: Connection, limit: int, after: UUID = FIRST) -> list[UUID]:
    """At most `limit` tasks with the mode on that are not closed, in the order of their IDs from the one after `after`
    on, going round to the first ones when fewer follow: a pass that names the last task of the pass before as `after`
    takes every task in turn, whether its state changed or not, so none starves (`jobs.sweep`)."""
    found = following(connection, limit, after)
    if len(found) < limit and after != FIRST:
        found += [task for task in following(connection, limit - len(found)) if task not in found]
    return found


def following(connection: Connection, limit: int, after: UUID = FIRST) -> list[UUID]:
    """`candidates` without going round: at most `limit` tasks behind the one `after`, fewer at the end of the list."""
    return [cast(UUID, row[0]) for row in connection.execute(_CANDIDATES, (MODE, after, limit)).fetchall()]


def facts(
    connection: Connection,
    task_id: UUID,
    switches: Switches | None,
    now: datetime,
    org: UUID | None = None,
    *,
    leads: bool = False,
    pull: Any = None,
    once: Once | None = None,
) -> tuple[machine.Facts, UUID | None] | None:
    """The facts of the task's pull request and the device of its newest main session (module docstring); `org` the
    task's organization, for whether the hub writes for it now (`Facts.hub_writes`, `writes.writes_for`); `leads`
    whether the hub leads the pull requests of the task's workgroup (`hubleads`, read by `step`); `pull` the row of
    `_PULL` when the caller read it already; `once` the reads the step shares."""
    if pull is None:
        pull = connection.execute(_PULL, (task_id,)).fetchone()
    if pull is None:
        return None
    return _facts_of(connection, task_id, pull, switches, now, org=org, leads=leads, once=once or Once())


def key_of(repo: str, number: int) -> str:
    """The key of a pull request in the driver state's `others`: `owner/name#number`."""
    return f"{repo}#{number}"


_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
"""The number of a pull request as `key_of` writes it, small enough for the database's `int`."""


def pull_of(key: str) -> tuple[str, int]:
    """The repository and the number of the pull request the key (`key_of`) names; a malformed one is a `ValueError`."""
    repo, _, number = key.rpartition("#")
    if not repo or _NUMBER.fullmatch(number) is None:
        raise ValueError("the key names no pull request")
    return repo, int(number)


def others(
    connection: Connection,
    task_id: UUID,
    switches: Switches | None,
    now: datetime,
    newest: str,
    *,
    leads: bool = False,
    once: Once | None = None,
) -> dict[str, Callable[[], tuple[machine.Facts, UUID | None]]]:
    """How to read the facts of every open pull request of the task besides the newest one (its key `newest`), by
    `key_of`, the newest first, each once (a pull request the task both opened and names in its title has two links);
    `leads` and `once` as for `facts`. Each is read by its own call, so one that fails stops no other (`failing`)."""
    once = once or Once()
    pulls: dict[str, Any] = {}
    for pull in connection.execute(_OPEN, (task_id,)).fetchall():
        pulls.setdefault(key_of(str(pull[1]), int(pull[2])), pull)
    pulls.pop(newest, None)
    return {
        key: partial(_facts_of, connection, task_id, pull, switches, now, own=False, leads=leads, once=once)
        for key, pull in pulls.items()
    }


def with_others(stored: dict[str, Any] | None, own: dict[str, Any]) -> dict[str, Any]:
    """The driver state `own` of the task's newest pull request with the `others` of the stored one and its failures
    (`FAILED`): every writer of the newest one's state keeps the states of the task's other open pull requests
    (`carry.keep`, `scope.keep`)."""
    return {**own, **{key: kept for key in (OTHERS, FAILED) if (kept := (stored or {}).get(key))}}


Named = tuple[machine.Reviewed | None, machine.Reviewed | None]
"""What `Facts.reviewed` holds: the last cleanly reviewed head of Review 1 and of Review 2."""


def reviewed_of(connection: Connection, pull: Any, kept: dict[str, Any] | None) -> tuple[Named, bool]:
    """The last head with a clean record of Review 1 and of Review 2 of a pull request (a row of `_PULLS`) before its
    current head (`machine.Facts.reviewed`, ADR-3099): each run's newest record on another head
    (`carry.RECORD_CANDIDATES`). None for both runs of a release pull request, of one a person requests changes on, and
    while the newest record of either run names a merge blocker or no result: then the review is the full one. A
    Review 2 record counts only as one of the model the approval policy asks for (`carry.record_counts`, ADR-1882);
    one that does not count is no earlier Review 2, so Review 2 is the full one. A head counts only while the base is
    proved unchanged and not rewritten since it came, and is named with the tip of the base the hub's
    comparison kept and the proved tip of the base (`basehold.held`).

    GitHub's review decision is empty also where the repository asks for no review, so a person's change request is
    read from `kept` as well, the usable facts of the present head: only `changes_requested` false proves that nobody
    requests changes. The second value says that an earlier head would be named but for facts that are not there yet, or
    for the tip of the base alone, whose two heads the hub keeps differ (`machine.Facts.reviewed_unread`)."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - as `review2_fallback_of`
    from agent_hub.merging import is_release  # noqa: PLC0415 - as `carry`

    from . import basehold, carry  # noqa: PLC0415 - the carry-over reads this module

    none: Named = (None, None)
    requested = pull[26] == "CHANGES_REQUESTED" or (kept is not None and kept.get("changes_requested") is not False)
    if requested or is_release(str(pull[23])):
        return none, False
    rows = connection.execute(carry.RECORD_CANDIDATES, (pull[10], pull[2], pull[4])).fetchall()
    if any(row[3] != machine.NO_DEFECT for row in rows):
        return none, False
    found = {
        int(row[0]): (str(row[2]), str(row[1]))
        for row in rows
        if row[0] != 2
        or carry.record_counts(
            str(pull[1]), str(pull[23]), row[5], lambda: review2_fallback.for_pull(connection, pull[10], int(pull[2]))
        )
    }
    records = {record: head for head, record in found.values()}
    same = basehold.held(connection, pull[10], int(pull[2]), records, head=str(pull[4]), base=str(pull[23]))
    if kept is None or any(tip is None for _started, tip in same.values()):
        return none, bool(same)
    named = {run: (head, record, *same[record]) for run, (head, record) in found.items() if record in same}
    return cast(Named, (named.get(1), named.get(2))), False


def _facts_of(
    connection: Connection,
    task_id: UUID,
    pull: Any,
    switches: Switches | None,
    now: datetime,
    *,
    own: bool = True,
    org: UUID | None = None,
    leads: bool = False,
    once: Once,
) -> tuple[machine.Facts, UUID | None]:
    """The facts of one pull request of the task (a row of `_PULLS`) and the device of its newest main session; `leads`
    whether the hub leads the pull requests of the task's workgroup (`hubleads`; off, every fact is as before the
    addendum "The hub leads every pull request" of ADR-1417). Only
    the task's newest pull request (`own`) gets new carry-over judgements and scopes: their judges read and write the
    driver state's own head (`carry.TASK_PULL`), so another open pull request gets no carriable runs and no scopable
    Review 1 and never waits `CARRY_WAIT` for a judgement that does not come. The switches still name what its kept
    state holds (`carry_on`, `scope_on`): a review carried over or a scope written while it was the newest still counts
    for its head (the addendum "Every open pull request"). Only the newest one gets the hub's own writes too
    (`Facts.hub_writes`, for the task's organization `org`): the writes job reads only the newest one's state
    (`agent_hub.coordinator.writes`), so another open pull request keeps the session's steps. `once` holds
    what the step read of the task already."""
    from . import writes  # noqa: PLC0415 - the writes module reads this one

    once.count.pulls += 1
    pull_id, repo, number, state, head, draft, labels, private, mergeable, current, repo_id, read, author = pull[:13]
    usable = read and hubfacts.fresh((head, *pull[13:22]), now, repo=str(repo))  # p.head and p.base follow (ADR-1478)
    built = cast(dict[str, Any] | None, pull[14])
    kept = built if usable else None
    triage = switches is not None and switches.enabled(COORDINATOR_CHECK_TRIAGE)
    ci = checks_of(kept, triage)
    rerun, stale = triage_of(kept, triage)
    light_workflows = light_of(built, repo, switches)
    # the record decides and the comments end (docs/platform/pull-request-records.md, "When the comments end"): the
    # jobs ask for records, the hub writes no label `ci` and no review comment, and the candidates and the head's own
    # reviews are records (`review_source.row`); after the way back only the comments count
    records = switches is not None and switches.enabled(RECORDS_DECIDE)
    reviews, unread = _reviews(connection, pull, built, records)
    # while the records decide only a carry the merge counts too is one: the record `review_carry` writes and the visual
    # baseline carry (`review_rows`), where a judgement of `coordinator.carry` counted for the machine alone
    carry_on = switches is not None and switches.enabled(COORDINATOR_REVIEW_CARRY) and not records
    scope_on = switches is not None and switches.enabled(COORDINATOR_REVIEW1_SCOPE)
    unreadable = pull[19] != "ok" or pull[20] is not None
    # the reader reads the repository: a judgement can come, only for the newest one (`own`)
    reads = own and not unreadable
    found_runs: frozenset[int] = frozenset()
    if reads and ((carry_on and not private) or scope_on):
        from . import carry  # noqa: PLC0415 - the carry-over reads this module

        found_runs = frozenset(carry.candidates(connection, repo_id, number, head, author, records=records))
    comparing: frozenset[int] = frozenset()
    if records and state == "open" and pull[19] == "ok":  # ADR-2930, every open one
        comparing = review_carry.pending(connection, repo_id, number, head) - reviews.keys()
    # a turn that hangs counts as ended (ADR-4700); a job the machine then orders has `wake` replace its session
    newest, hangs = _judged_main(connection, task_id, now, leads=leads, once=once)
    session, device = (None, None) if newest is None else (newest[1], newest[2])
    busy_since, quiet_since = once(helpers_of, connection, task_id)
    if newest is not None and newest[3] is not None:
        # the main session's newest change counts as well: a run is judged ended only after the whole task was quiet
        quiet_since = newest[3] if quiet_since is None else max(quiet_since, newest[3])
    ended = gone(newest, now)
    # a session that is gone ends no turn any more: the machine orders the head's next job, which `wake` starts a
    # session for (the addendum of 2026-12-21); one the early-stop check may still continue has not ended it yet
    turn_ended = (session in TURN_ENDED and not once(continuing, connection, newest, switches, now)) or ended
    work, mixed = None, False
    # the newest change of a turn that hangs is its start: the job that began it is over now (`State.taken`)
    rested = now if hangs else newest[3] if newest is not None and turn_ended else None
    if leads:
        working = once(working_of, connection, task_id, now)
        reviewed = reviews[1].at if 1 in reviews else None
        work = work_on(working, key_of(repo, number), newest, _worked(connection, working, newest, once), reviewed)
        mixed = not turn_ended and working.mixed(cast(Any, newest)[0], key_of(repo, number))
        # a turn on another pull request, or one the hub ties to none, holds this one no longer (ADR-3486)
        turn_ended = turn_ended or working.touches.on(cast(Any, newest)[0], None) != key_of(repo, number)
        # nor does a session that took the place of the one with its job and has not begun: it has no turn yet, and
        # `machine._left` leaves the job to it, no longer than the longest wait of the step (ADR-4700 point 10)
        turn_ended = turn_ended or work.starting
        busy_since, quiet_since = work.busy_since, work.quiet_since  # the other pull requests' work left out
    merge = mergeable if current else "unknown"  # ADR-1137 keeps the last answer
    prepared = merge == "conflict" and basemerge.enabled(switches)  # ADR-1469: the files of both sides
    # read only while a run of the head still lacks its review: no other job names it (ADR-3099)
    named, named_unread = reviewed_of(connection, pull, kept) if records and len(reviews) < 2 else ((None, None), False)
    found = machine.Facts(
        repo=repo,
        number=number,
        open=state == "open",
        head=head,
        draft=draft,
        labels=tuple(labels),
        private=private,
        mergeable=merge,
        ci=ci,
        rows_open=kept is not None and checks.rows_state(kept) != "success",
        checks_stale=kept is None,
        refused=ignores.refused(((kept or {}).get(check_details.KEY) or {}).get(ignores.KEY)),
        notice=check_details.held((kept or {}).get(check_details.KEY), check_details.NOTICE_MISSING),
        review1=reviews.get(1),
        review2=reviews.get(2),
        turn_ended=turn_ended,
        # a job delivered to a session that ended comes again (machine docstring, "An interrupted job"), and a review
        # run is judged by the task's subagents ("A review that runs or ended", test (a) of 2026-12-23)
        gone=ended,
        proven_at=None if kept is None else pull[32],
        built_at=None if kept is None else pull[16],
        helpers_read=True,
        helper_busy_since=busy_since,
        helper_quiet_since=quiet_since,
        helping=work is not None and work.helping,
        writing=work is not None and work.writing,
        mixed=mixed,
        rested=rested,
        testing=work is not None and work.testing,
        reviewing_since=None if work is None else work.reviewing_since,
        review_waits=work is not None and work.review_waits,
        review_began=None if work is None else work.review_began,
        review_created=None if work is None else work.review_created,
        review_refused=None if work is None else work.review_refused,
        own_review_since=None if work is None else work.own_review_since,
        wrote_at=None if work is None else work.wrote_at,
        building=work is not None and work.building,
        operating=once(operating, connection, task_id) if work is None else work.operating,
        **checking(connection, repo_id, head),
        fixer=merge == "conflict" and autofix.in_effect(connection, switches, pull_id),
        # a private repository carries nothing (its suite needs a comment of the head); a later Review 1 is scoped there
        # too
        carriable=found_runs if carry_on and not private else frozenset(),
        comparing=comparing,
        carry_on=carry_on,
        # the light checks have a run on the head, whatever the freshness of the facts' other values (ADR-1468)
        light_ran=pull[13] == head and built is not None and built.get("light_missing") is False,
        light_unread=kept is not None and kept.get(hubfacts.LIGHT_UNREAD) is True,
        scopable=scope_on and 1 in found_runs,
        scope_on=scope_on,
        overlap=basemerge.taken(kept) if prepared and kept is not None else None,
        overlap_pending=prepared and not usable,
        rerun=rerun,
        rerun_unread=rerun_unread(kept, triage),
        **(_hub_reruns(connection, pull, kept, switches) if ci == "failure" and rerun else {}),
        stale=stale,
        light=light_workflows,
        branch=str(pull[22]),
        base=str(pull[23]),
        hub_writes=own and org is not None and writes.writes_for(org),
        records=records,
        reviewed=named,
        reviewed_unread=named_unread,
        # the closing record alone counts (owner decision of 2026-12-23, `agent_hub.records.hub_records`)
        records_decide=kinds.decides(switches, "closing"),
        review2_unread=unread,
        # ADR-1882 second amendment of 2026-12-23: the base's model where the pull request's task cannot start the
        # preferred one, read only once the head has a Review 1 (a `review_2` job comes only after a clean one)
        review2_model=(
            unstartable_model(connection, repo, str(pull[23]), repo_id, number) if reviews.get(1) is not None else None
        ),
        # GitHub's count of the files of the diff against the merge base, read for exactly this head (ADR-1417
        # addendum of 2026-12-22); a count of another head, or none yet, is not counted yet (`change_read` false): a
        # newly observed head waits at most `CARRY_WAIT` for it, a head observed earlier decides as before; while the
        # reader cannot count, the change of an earlier head of the pull request counts for the new one
        unchanged=pull[24] == 0 and pull[25] == head,
        change_read=pull[25] == head or (unreadable and (pull[24] or 0) > 0),
        merge_last=mergeable if pull[27] else None,
        unreadable=unreadable,
        wait=wait_of(connection, task_id, kept, triage, pull=(repo_id, number)) if ci == "pending" else machine.NO_WHY,
        **({} if work is None else _led(connection, work, pull, kept, merge, red=ci == "failure")),
    )
    first = found.review1
    if found.leads and (
        light_absent(repo, Delivered(*pull[28:31]), kept, built, None if first is None else first.at)
        # ADR-3419: a status of the controller alone is no start, it may wait or have stopped
        or (light.platform_runs(repo) and not light_begun.has_begun(connection, repo_id, number, now, records=records))
    ):
        found = _unstarted(connection, found, repo_id)
    return _held(connection, task_id, found, pull, kept), device


def _unstarted(connection: Connection, found: machine.Facts, repo_id: Any) -> machine.Facts:
    """The facts `found` of a head that lacks light checks the hub owes, with what the hub's own stored starts say about
    them (`prflow.live.starts_of`), read only while the pull request waits for exactly that."""
    if found.wait[0] != machine.LIGHT_MISSING:
        return replace(found, light_absent=True)
    from agent_hub.prflow import live  # noqa: PLC0415 - the flow reads the coordinator's light checks

    lost, tried = live.starts_of(connection, repo_id, found.number, found.head)
    return replace(found, light_absent=True, light_lost=lost, light_tried=tried)


def _held(
    connection: Connection, task_id: UUID, found: machine.Facts, pull: Any, kept: dict[str, Any] | None
) -> machine.Facts:
    """The facts `found` with what keeps the hub from the merge of a head whose checks are green, while the hub leads
    (ADR-3371)."""
    if not found.leads or found.ci != "success" or kept is None:
        return found
    from . import finish  # noqa: PLC0415 - the merge area reads the coordinator

    repo, number = pull[10], int(pull[2])
    held = finish.hold_of(connection, task_id, repo, number, str(pull[23]), kept=kept)
    more: dict[str, Any] = {}
    if held.read and held.hold is None and not found.draft:
        more = finish.merging_of(connection, repo, number)
    requests = finish.requests_of(kept) if held.read else None
    named: dict[str, Any] = {"hold_read": held.read, "hold": held.hold, "session_ready": held.session_ready}
    return replace(found, requests=requests, **{**named, **more})


def _hub_reruns(
    connection: Connection, pull: Any, kept: dict[str, Any] | None, switches: Switches | None
) -> dict[str, Any]:
    """Whether the hub re-runs the red runs of a pull request (a row of `_PULLS`) itself, and when it did for the head
    (`machine.Facts.hub_reruns`, `hub_reran`); `kept` its usable facts. The planner re-runs nothing of a fork
    (`agent_hub.prflow.plan`), so such a pull request keeps the job `rerun`."""
    from agent_hub.prflow import live  # noqa: PLC0415 - the flow reads the coordinator's light checks

    own = kept is not None and kept.get("fork") is False
    return {
        "hub_reruns": own and live.reruns(switches, cast(UUID, pull[31])),
        "hub_reran": live.reran_at(connection, pull[10], int(pull[2]), str(pull[4])),
    }


@dataclass(frozen=True)
class Delivered:
    """What GitHub's deliveries say of the checks of a head, without a read of the hub (`_PULLS`)."""

    statuses: Sequence[str] = ()
    """The names of the commit statuses, and `light.STATUS` as well where a check run of that name stands there: the
    platform's CI controller reports its aggregate in either form (ADR-871 section 10)."""
    workflows: Sequence[str] = ()
    """The workflows of the check runs that were not skipped (`hub.core_check`), `''` for a run whose workflow neither
    the reader named yet (`agent_hub.pulls.handoff._suite_workflow`) nor the mirror, by the run's check suite."""
    files: Sequence[str] = ()
    """The files of the workflow runs that were not skipped (`hub.gh_workflow_run`, empty while the mirror is off)."""

    def light_missing(self, repo: str) -> bool:
        """A light workflow of `repo` has no run, by its name or its file; not claimed where the hub knows none, or
        while a run of an unknown workflow lies on the head."""
        if "" in self.workflows:
            return False
        files = {file.rpartition("/")[2] for file in self.files}
        pairs = zip(light.workflows_of(repo), light.runs_of(repo), strict=True)
        return any(file not in files and name not in self.workflows for file, name in pairs)


def light_absent(
    repo: str,
    delivered: Delivered,
    kept: dict[str, Any] | None,
    built: dict[str, Any] | None,
    reviewed_at: datetime | None = None,
) -> bool:
    """The hub knows that a light check of the head has no run (`machine.Facts.light_absent`). Where the platform's CI
    controller runs the light checks (`light.platform_runs`), their aggregate `light.STATUS` is missing among the
    delivered statuses and check runs, whatever else lies on the head; one that is there but shows no begun check, or
    is not the platform's own, is judged by `light_begun` (`_facts_of`). Elsewhere the usable facts of the head (`kept`)
    say whether a required workflow has no run (`light_missing`), unless their build could not read the runs
    (`hubfacts.LIGHT_UNREAD`); without such an answer, as while the reader is throttled, the delivered runs say it
    (`Delivered.light_missing`). There the hub starts none for the head of a fork or a draft a person holds
    (`agent_hub.prflow.start`), so none is owed - as the newest facts of the pull request say (`built`, also those of an
    earlier head; without any it is not known); a Review 1 of the head newer than the hold (`reviewed_at`) ends it, as
    at the start."""
    from agent_hub.automerge.rules import draft_hold  # noqa: PLC0415 - the rules read the GitHub app's errors

    if light.platform_runs(repo):
        return light.STATUS not in delivered.statuses
    if built is None or built.get("fork") is True:
        return False
    if built.get("draft_hold", "none") != "none":
        since = built.get("draft_held_at")
        if built["draft_hold"] != "held" or not isinstance(since, str) or not draft_hold.released(since, reviewed_at):
            return False
    if kept is not None and "light_missing" in kept and kept.get(hubfacts.LIGHT_UNREAD) is not True:
        return kept["light_missing"] is True
    return delivered.light_missing(repo)


def _led(
    connection: Connection, work: Work, pull: Any, kept: dict[str, Any] | None, merge: str, *, red: bool
) -> dict[str, Any]:
    """What only a hub that leads reads of a pull request (a row of `_PULLS`; `machine.Facts.leads`, the
    fields after it, `unfit` and `base_checks`); `kept` the usable facts of the head, `red` whether its checks are,
    `merge` its merge state (`machine.Facts.mergeable`), `work` the task's work on it."""
    from . import basered, finish  # noqa: PLC0415 - the merge area and the flow read the coordinator

    conflict, failed = merge == "conflict", kept if red else None
    timed_out = timed_out_of(connection, pull[10], str(pull[4]), str(pull[23]), failed)
    first_loss = failed is not None and check_details.first_loss(failed)
    return {
        "unfit": None if kept is None else finish.unfit(kept),
        "base_checks": basered.read(connection, pull[10], str(pull[4]), str(pull[23]), failed),
        "fix_open": merge != "clean" and autofix.repairing(connection, pull[0], str(pull[4]), conflict=conflict),
        "leads": True,
        "operated_at": work.operated_at,
        "rested_since": work.rested_since,
        "may_work": work.may_work,
        "untied": work.untied,
        "lost": work.lost,
        "lost_at": work.lost_at,
        "starting": work.starting,
        "held": personwaits.waits(connection, pull[0]),
        "timed_out": timed_out,
        "first_loss": first_loss,
        "restart_until": _restart_until(connection, pull, first_loss=first_loss) if timed_out else None,
    }


def _restart_until(connection: Connection, pull: Any, *, first_loss: bool) -> datetime | None:
    """`machine.Facts.restart_until` of a pull request (a row of `_PULLS`) whose light runs were lost: as long as the
    planner waits for the newest second start the hub carried out of them; None without one."""
    from agent_hub.prflow import live, plan  # noqa: PLC0415 - the flow reads the coordinator's light checks

    at, count = live.restarted(connection, pull[10], int(pull[2]), str(pull[4]))
    return None if at is None else plan.restart_end(at, count, first_loss=first_loss)


_WHY = (
    "SELECT r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL, r.reader, r.reader_reset_at,"
    " r.reconcile_seconds, r.read_error, r.read_failure, r.read_failure_status, r.read_failure_words,"
    " r.read_failure_at, r.read_failure_remaining, r.read_failure_reset_at, p.id IS NOT NULL, f.failure"
    " FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = ct.repo_id AND f.number = ct.number"
    " WHERE ct.task_id = %s AND (ct.role = 'created' OR ct.source = 'title')" + _UNHANDED + "{pull}"
    " ORDER BY 1 DESC, ct.number DESC LIMIT 1"
)
"""What the hub keeps of the task's pull request when `_PULL` finds none (`start_reason_of`): a listed one first; with
`{pull}` of exactly one pull request of the task (`wait_of` of each one, addendum "Every open pull request")."""


FAILED_READS = ("read_failed", "read_throttled")
"""The reasons whose failed read the state and the audit keep (`State.start_code`, `State.start_read`): GitHub's error
and the account's quota, never a silent wait (E-88)."""
_READ = (("status", "read_status"), ("at", "read_at"), ("remaining", "read_remaining"), ("reset_at", "read_reset_at"))
"""`reads.reason_of`'s detail by auto-merge's audit names (`contracts/audit/pr.auto_merge.json`); GitHub's free-text
message stays with the link's state, as in auto-merge's audit."""


def start_reason_of(connection: Connection, task_id: UUID, pull: tuple[UUID, int] | None = None) -> machine.Why:
    """Why the hub keeps no pull request of the task (`State.start_reason`): auto-merge's reason of a link without facts
    (`agent_hub.automerge.reads.reason_of`) - `not_tied` without a pull request the hub tied to the task, `not_core` for
    one in a repository the hub does not coordinate, `read_failed` (`not_configured`, ...) or `read_throttled` while the
    reader cannot read it, `not_read_yet` before it read it - and for `read_failed` and `read_throttled` the failed read
    from the hub's own records (code, status, time, remaining points, reset time; only those the hub holds). With
    `pull` (its repository's row and number) the reason of exactly that pull request of the task."""
    if pull is None:
        row = connection.execute(_WHY.format(pull=_OWN), (task_id,)).fetchone()
    else:
        query = _WHY.format(pull=" AND ct.repo_id = %s AND ct.number = %s")
        row = connection.execute(query, (task_id, *pull)).fetchone()
    reason, detail = reads.reason_of(reads.NOT_TIED if row is None else reads.Read(True, *row))
    if reason not in FAILED_READS:
        return reason, None, ()
    code = detail.get("code")
    read = tuple(sorted((name, detail[key]) for key, name in _READ if detail.get(key) is not None))
    return reason, None if code is None else str(code), read


def wait_of(
    connection: Connection,
    task_id: UUID,
    kept: dict[str, Any] | None,
    triage: bool = False,
    *,
    pull: tuple[UUID, int] | None = None,
) -> machine.Why:
    """Why the checks of the head are `pending` (`Facts.wait`, item 6b of the second live test): without facts the hub
    may decide on (`kept` None), auto-merge's read reason of the task's pull request with its code and failed read
    (`start_reason_of`, the same reasons, read in the sweep only and only while the checks are pending); else
    `fork_head` or `light_missing` while a light workflow of the lifecycle has no run on the head, the first when the
    branch is in a fork, whose light checks the hub never starts; else `checks_held` when the checks
    of the head - those `checks_of` judges, the triage's with `triage` - are `failure` without a red check (a failed A38
    verdict status, a skipped or neutral run, the gate's hold: nothing turns green by itself), unless a re-run still
    goes (`going`, ADR-1467) or a check of the head has no result yet (`checks.RUNNING`: the gate holds a head already
    while its light checks run, and their end changes that); else `checks_pending`."""
    if kept is None:  # the reason of exactly the pull request decided (`pull`), not of the task's newest
        return start_reason_of(connection, task_id, pull)
    if kept.get("light_missing") is not False:
        return machine.FORK_HEAD if kept.get("fork") is True else machine.LIGHT_MISSING, None, ()
    judged = kept.get("triage") if triage else None
    if isinstance(judged, dict):
        state, going = judged.get("checks"), judged.get("going") is True
    else:
        state, going = (kept.get(checks.LIGHT_ALONE) or kept).get("checks"), False
    if state == "failure" and not going and kept.get(checks.RUNNING) is not True:
        return machine.CHECKS_HELD, None, ()
    return machine.CHECKS_PENDING, None, ()


NOT_TIED, NOT_CORE = "not_tied", "not_core"
"""Two of auto-merge's reasons of a link without facts (`reads.reason_of`)."""
NOT_NAMED = "not_named"
"""The reason of a hand-back of a place no row names in the clear: the hub cannot name its pull request
(`hand_backs`)."""
HAND_BACK_REASONS = (*reads.READ_REASONS, NOT_NAMED)
"""Every reason a hand-back names: auto-merge's reasons of a link without facts (the machine's start reasons) and
`not_named`."""
LASTING = (NOT_TIED, NOT_CORE, NOT_NAMED)
"""The reasons that hold until a person or a row changes something (`not_tied`, `not_core`, `not_named`): their
hand-back comes at once. Every other reason is the reader's - it has not read the pull request yet, or cannot read it
now - while the task's own link of a coordinated repository names the pull request, which the machine drives once it is
read (`hand_backs`)."""
HAND_BACK_AFTER = READ_BOUND
"""How long after the task's newest involvement row of such a pull request the hand-back waits for the machine: the
supervision's bound of a pull request the hub has not read (`supervision.rules.READ_BOUND`), reused."""
_INVOLVED = (
    "SELECT g.epoch, g.tag, g.at, g.ids, g.roles, c.repo_id, c.number, r.full_name, p.head_sha,"
    " l.wg_id IS NOT NULL OR (p.id IS NOT NULL AND r.unlisted_at IS NULL),"
    " p.id IS NOT NULL AND r.unlisted_at IS NULL AND r.coordinated FROM"
    " (SELECT i.wg_id, i.epoch, i.tag, max(i.at) AS at, array_agg(i.id::text ORDER BY i.at, i.id) AS ids,"
    " array_agg(i.role ORDER BY i.at, i.id) AS roles FROM hub.pr_involvement i WHERE i.task_id = %(task)s"
    " AND i.role = ANY(%(roles)s) GROUP BY i.wg_id, i.epoch, i.tag) g"
    " LEFT JOIN hub.pr_link l ON l.wg_id = g.wg_id AND l.epoch = g.epoch AND l.tag = g.tag"
    # the pull request in the clear of the newest row of the place that carries one, whichever task's row it is (a
    # person's row and a row of an older device carry none): one probe of `pr_involvement_pull`
    " LEFT JOIN LATERAL (SELECT ct.repo_id, ct.number FROM hub.pr_involvement x JOIN hub.core_pull_task ct"
    " ON ct.id = x.id WHERE x.wg_id = g.wg_id AND x.epoch = g.epoch AND x.tag = g.tag ORDER BY x.at DESC, x.id DESC"
    " LIMIT 1) c ON true"
    " LEFT JOIN hub.core_repo r ON r.id = c.repo_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = c.repo_id AND p.number = c.number"
    " WHERE l.outcome IS NULL AND coalesce(p.state, 'open') = 'open' ORDER BY g.at, g.epoch, g.tag"
)
"""The open pull requests the task takes part in (`involved`): its involvement rows in a working role by the index
`pr_involvement_task`, one place `(epoch, tag)` each, whose link (if any) has no outcome and whose pull request, where
the hub keeps it, is open."""
_DRIVEN = "SELECT p.repo_id, p.number" + _PULLS[_PULLS.index(" FROM hub.core_pull_task") :].replace(
    _braced(SOLE), ""
).format(open=" AND p.state = 'open'")
"""The open pull requests of the task's links the machine drives, by repository and number: every one of `_OPEN`, and
those it drives for another task (`SOLE`), which this task is never told to run itself."""
_DRIVABLE = _DRIVEN.replace(UNHANDED, "")
"""The same, also those the task handed back: the pull requests whose hand-back ends while the hub leads (`hand_backs`,
ADR-3398)."""


def hand_key(epoch: int, tag: str) -> str:
    """The key of a hand-back in the driver state's `others`: the pull request's opaque place, never its name."""
    return f"{HANDED}{epoch}:{tag}"


@dataclass(frozen=True)
class Place:
    """An open pull request the task takes part in (`involved`): its key (`hand_key`), the time of the task's newest
    working row of it, the first row of each role, and - where a row of it names it in the clear - its repository's
    row and number, the repository's name and the head the hub keeps. `watched`: the hub learns when the pull request
    ends, by its link or by its reader; `core`: the reader keeps it in a listed, coordinated repository, so ADR-1517's
    guard decides it."""

    key: str
    at: datetime
    rows: tuple[tuple[str, str], ...]
    pull: tuple[UUID, int] | None
    repo: str | None
    head: str | None
    watched: bool
    core: bool

    @property
    def name(self) -> tuple[str | None, int] | None:
        """Its pull request as `Taken` names it; None where no row names it in the clear."""
        return None if self.pull is None else (self.repo, self.pull[1])


def involved(connection: Connection, task_id: UUID) -> list[Place]:
    """The open pull requests the task takes part in, in a working role (`contexts.watch.WORKING_ROLES`), the oldest
    first (`_INVOLVED`)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pull request areas

    found: list[Place] = []
    for epoch, tag, at, ids, roles, repo_id, number, repo, head, watched, core in connection.execute(
        _INVOLVED, {"task": task_id, "roles": list(watch.WORKING_ROLES)}
    ).fetchall():
        first: dict[str, str] = {}
        for row_id, role in zip(ids, roles, strict=True):
            first.setdefault(str(role), str(row_id))
        pull = None if repo_id is None else (cast(UUID, repo_id), int(number))
        rows = tuple((row_id, role) for role, row_id in first.items())
        key = hand_key(int(epoch), str(tag))
        found.append(Place(key, cast(datetime, at), rows, pull, repo, head, bool(watched), bool(core)))
    return found


def _offered_back(
    connection: Connection,
    task_id: UUID,
    place: Place,
    state: machine.State,
    now: datetime,
    *,
    main: Newest,
    once: Once,
) -> machine.State:
    """While the hub leads, the delivered hand-back of an open pull request ordered again when nobody works on it
    (ADR-3398, as `machine._rested`): the task's session has ended its turn (the caller), no subagent and no operation
    of the task runs, and the bound of `machine.growing` passed since the delivery and since the newest change of any
    session of the task; at the latest `machine.CHECKS_WAIT` after the delivery. Not one ADR-1517's guard decides
    (`Place.core`), which orders its session every hour, and not one whose end the hub never learns (`Place.watched`):
    it would come again after the merge."""
    order = state.order
    if order is None or order.delivered_at is None or not place.watched or place.core:
        return state
    waits = machine.growing(order.reoffered)
    if now - order.delivered_at <= waits:
        return state
    if now - order.delivered_at <= machine.CHECKS_WAIT:
        busy, quiet = once(helpers_of, connection, task_id)
        ends = (quiet, None if main is None else main[3])
        recent = any(at is not None and now - at <= waits for at in ends)
        if recent or busy is not None or once(operating, connection, task_id):
            return state
    again = replace(order, reoffered=order.reoffered + 1, leads=True)  # also one ordered before the hub led
    return replace(state, order=machine.repeated(again, now, lambda: UUID(uuid7())), since=now)


def hand_backs(
    connection: Connection,
    task_id: UUID,
    handed: dict[str, Any],
    now: datetime,
    main: Newest,
    *,
    failures: failing.Failures,
    leads: bool = False,
    unread: Collection[str] = (),
    once: Once | None = None,
) -> list[Decision]:
    """The hand-back (the addendum "The hand-back" of ADR-1417): once the task's newest main session has ended its turn
    (`TURN_ENDED`) or is `gone`, every open pull request the task takes part in (`involved`) that the machine does not
    drive, for it or for another task its link shares it with (`_DRIVEN`), gets exactly one job `hand_back` naming why:
    the machine's start reason of that pull request (`start_reason_of`) where a row of it names it in the clear, else
    `not_named` - the hub cannot name it. A place no row names waits while the machine drives an open pull request of
    the task that no place of the task names (its title link has no involvement row, so the place may be that pull
    request), until a row names the place or no such pull request is left. A reason of the reader (not one of `LASTING`)
    counts only `HAND_BACK_AFTER` after the task's newest working row of it, so a pull request the machine is about to
    drive is not handed back. A hand-back is kept under its key (`hand_key`) and never given again; it stays handed back
    while its pull request is open - the machine gives it no job (`_UNHANDED`), also once the reader reads it or a title
    link names it - and drops out once its link has an outcome or the hub keeps it closed (`_held_backs` keeps one whose
    job may still run).

    While the hub leads the pull requests of the task's workgroup (`leads`, `hubleads`; ADR-3398) a hand-back lasts
    only as long as the machine cannot drive the pull request: once it can (`_DRIVABLE`: the reader read it, its
    repository is coordinated or a link ties it), every place of it drops out here, and the next pass drives it as every
    other one. One that stays is ordered again when nobody works on it (`_offered_back`).

    One pull request gets one job, whatever the order its places come in (the task's rows of it may lie under several
    key epochs, each its own place), decided in three steps from one view of the pass:

    1. Every kept hand-back is named as this pass's rows name it: a place a row names only now, or under a renamed
       repository, puts that repository and number on its kept state, no new job.
    2. The pull requests the task handed back are read from that complete view: every kept state that names one by
       repository and number (also one whose place is no longer open). This is `handed_back`'s condition in Python:
       its first half reads the same repository and number of the stored state, and its by-place half (an
       involvement row of the place names the pull request) is the naming of step 1, which this pass writes.
    3. Each new place, oldest first, is decided against that view: one of a pull request handed back already is kept
       under its own key with that kept reason, without a job (`_WHY` leaves a handed-back pull request out, so its own
       reason would be a false one); of several new places of one pull request not yet handed back, the oldest gets
       the job and joins the view, the others are kept with its reason (`Decision.follows`: they drop with it when
       the job must wait, `_followed`).

    `unread` are the places whose kept hand-back the machine cannot read (`failing`): it stays as it is, and the place
    is no new one. Once such a hand-back is given up (`failing.UNREAD_WAIT`), its place is a new one, which gets its job
    once more: the hub no longer knows whether the session got it. What is read for one place alone fails for it alone
    (`failures`): a kept one stays as it is stored, a new one is decided again in the next pass, with every further
    place of its pull request."""
    places = involved(connection, task_id)
    if not places:
        return []
    once = once or Once()
    ended = main is None or main[1] in TURN_ENDED or gone(main, now)
    driven = {(cast(UUID, row[0]), int(row[1])) for row in connection.execute(_DRIVEN, (task_id,)).fetchall()}
    # a driven pull request no place names in the clear: an unnamed place may be it (its title link has no row)
    unnamed = bool(driven - {place.pull for place in places if place.pull is not None})
    kept, taken = _handed_view(places, handed)
    places = [place for place in places if place.key not in unread]
    if leads and handed:
        # what the machine can drive is handed back no longer: its places drop out (`_held_backs` keeps one whose
        # delivered job may still run)
        ending = {(cast(UUID, row[0]), int(row[1])) for row in connection.execute(_DRIVABLE, (task_id,)).fetchall()}
        places = [place for place in places if place.pull not in ending]
    # a pull request the machine drives is never a candidate: its waits (`machine.WAITS`, `no_change_yet` among them)
    # are waits for the session or the reader, no outcome without a job
    places = [
        place
        for place in places
        if place.key in kept or (ended and not (place.pull in driven if place.pull is not None else unnamed))
    ]
    # what each place reads for itself, once for the oldest of several new places of one pull request: a later one has
    # the same reason and a newer row (`involved` orders by it), so it follows that one or waits with it
    reads: dict[str, Callable[[], machine.State | None]] = {}
    asked = set(taken)
    for place in places:
        if place.key in kept:
            state = kept[place.key] = _unconfirmed(kept[place.key], now)
            if leads and ended and not (place.pull is None and unnamed):
                reads[place.key] = partial(_offered_back, connection, task_id, place, state, now, main=main, once=once)
        elif place.name is None or place.name not in asked:
            reads[place.key] = partial(_new_back, connection, task_id, place, now, leads=leads)
            if place.name is not None:
                asked.add(place.name)
    return _placed(places, kept, taken, failures.each(reads), handed, lost=failures.found)


def _new_back(
    connection: Connection, task_id: UUID, place: Place, now: datetime, *, leads: bool
) -> machine.State | None:
    """The hand-back of a new place (`hand_backs` step 3); None while its reason is one of the reader within
    `HAND_BACK_AFTER`: the reader has not read it yet, or cannot read it now, so the machine may still drive it."""
    why = (NOT_NAMED, None, ()) if place.pull is None else start_reason_of(connection, task_id, place.pull)
    if why[0] not in LASTING and now - place.at < HAND_BACK_AFTER:
        return None
    return _handed(place, why, now, leads=leads)


def _placed(
    places: list[Place],
    kept: dict[str, machine.State],
    taken: Taken,
    states: Mapping[str, machine.State | None],
    handed: dict[str, Any],
    *,
    lost: Collection[str],
) -> list[Decision]:
    """Step 3 of `hand_backs`: each of the `places` decided against the view of the pass (`kept` and `taken`), the
    oldest first (`involved`), with the `states` read for it; a kept one whose read failed (`lost`) is left out."""
    found: list[Decision] = []
    for place in places:
        extra = {} if place.pull is None else {"number": place.pull[1]}
        state = states.get(place.key)
        if place.key in kept:
            if place.key not in lost:
                before = machine.State.of(handed[place.key])
                found.append(Decision(place.key, extra, before, state or kept[place.key]))
        elif place.name is not None and place.name in taken:
            # kept under its own key with the kept reason, without a job; one of this pass's job follows it
            leading, leader = taken[place.name]
            same = replace(leading, order=None)
            found.append(Decision(place.key, extra, same, same, follows=leader))
        elif state is not None:
            found.append(Decision(place.key, extra, machine.State(), state))
            if place.name is not None:
                taken[place.name] = (state, place.key)
    return found


Taken = dict[tuple[str | None, int], tuple[machine.State, str | None]]
"""The pull requests the task handed back, by repository and number: the kept state that names each, and the key of
its place where its job is one of this pass (`hand_backs` step 3), else None."""


def _handed_view(places: list[Place], handed: dict[str, Any]) -> tuple[dict[str, machine.State], Taken]:
    """Steps 1 and 2 of `hand_backs`: every kept hand-back of an open place named as this pass's rows name it (by
    key), and from that complete view the pull requests the task handed back - every kept state that names one, also
    of a place no longer open; of several, the one that holds the job."""
    kept: dict[str, machine.State] = {}
    for place in places:
        if place.key in handed:
            was = machine.State.of(handed[place.key])
            number = None if place.pull is None else place.pull[1]
            named = place.pull is None or (was.repo, was.number) == (place.repo, number)
            kept[place.key] = was if named else replace(was, repo=place.repo, number=number)
    taken: Taken = {}
    for key, value in handed.items():
        state = kept.get(key) or machine.State.of(value)
        if state.number is not None and ((state.repo, state.number) not in taken or state.order is not None):
            taken[(state.repo, state.number)] = (state, None)
    return kept, taken


def _followed(decisions: list[Decision]) -> list[Decision]:
    """The decisions after `_one_job`, without a place kept for a job of this pass (`Decision.follows`) that is not
    taken because it must wait: that place is decided again with its job's place in the next pass, so the pull
    request is never kept as handed back without its job."""
    jobs = {item.key for item in decisions if _new(item.before.order, item.after.order)}
    return [item for item in decisions if item.follows is None or item.follows in jobs]


def _unconfirmed(state: machine.State, now: datetime) -> machine.State:
    """The delivery wait of a kept hand-back (ADR-1417 addendum "No silent stall", the rule of
    `machine._unconfirmed` without its `_answered`: a hand-back leaves no result the hub reads): a job not confirmed
    within `DELIVERY_BOUND` becomes `overdue` once, which `_rows` audits `undelivered`, and its device is told of it
    again without an end (`machine.retold`); it stays listed, and holds another hand-back of the task (`_one_job`)."""
    order = state.order
    if order is None or order.delivered_at is not None:
        return state
    return replace(state, order=machine.retold(order, now))


def _held_backs(
    handed: dict[str, Any],
    open_keys: Collection[str | None],
    running: Callable[[machine.State], bool],
    failures: failing.Failures,
) -> list[Decision]:
    """The kept hand-backs whose pull request dropped out of `involved` (its link has an outcome, or the hub keeps it
    closed) while their delivered job's turn may still run (`_delivered`, `_running`): kept as they are and holding
    another hand-back of the task (`_one_job`), as a kept pull request of the machine that is no longer open (`step`'s
    `busy`). Every other one drops out: an undelivered job of a pull request that is closed or merged is never
    handed. The turn of each is read by itself (`failures`): one that cannot be read stays as it is stored."""
    states = {key: machine.State.of(value) for key, value in handed.items() if key not in open_keys}
    runs = failures.each({key: partial(running, state) for key, state in states.items() if _delivered(state)})
    return [
        Decision(key, {} if state.number is None else {"number": state.number}, state, state)
        for key, state in states.items()
        if runs.get(key)
    ]


def _handed(place: Place, why: machine.Why, now: datetime, *, leads: bool = False) -> machine.State:
    """The state of a new hand-back: the step `handed_back` with its reason (`State.start_reason`, audited after the
    job's row as the reason of `start` is) and the job `hand_back`. It keeps no head, so no carry-over or scope reads
    it as a pull request's state (`carry._CARRIED`)."""
    reason, code, read = why
    order = machine.Order(
        id=UUID(uuid7()),
        kind=machine.HAND_BACK,
        head=place.head or "",
        at=now,
        reason=reason,
        involved=place.rows,
        leads=leads,
    )
    number = None if place.pull is None else place.pull[1]
    return machine.State(
        step=machine.HANDED_BACK,
        repo=place.repo,
        number=number,
        since=now,
        order=order,
        start_reason=reason,
        start_code=code,
        start_read=read,
    )


def in_ms(now: datetime) -> datetime:
    """The time as the driver state keeps it (milliseconds, `format_time`)."""
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


UNDELIVERED, SESSION_ENDED = "undelivered", "session_ended"
"""The reasons of a job's own audit row (`step`): it stayed unconfirmed for `supervision.rules.DELIVERY_BOUND`, or the
hub started a main session for it (`wake`)."""


def _job(order: machine.Order) -> dict[str, str]:
    """What an audit row names of a job: its kind and the head it is for (gap 2 of the second live test); a hand-back
    of a pull request the hub keeps no head of names none. A job that comes again on the same head for another cause
    names its cause (`_cause`)."""
    cause = _cause(order)
    return {
        "job": order.kind,
        **({"head": order.head} if order.head else {}),
        **({"cause": cause} if cause is not None else {}),
    }


def _cause(order: machine.Order) -> str | None:
    """What a job `fix_checks` or `write_back` is for, so that the figures tell a second one for another cause from a
    doubled one (`agent_hub.coordinator.figures`); None for every other job. A `write_back` names the kind of its write;
    a `fix_checks` what `machine._red` compares: the rows of the heavy runs or a light check, the findings of a review,
    the database change notice, and the refused rows by a digest, never by their names."""
    if order.kind == machine.WRITE_BACK:
        return order.reason
    if order.kind != machine.FIX_CHECKS:
        return None
    named = [order.reason or "light"]
    named += ["findings"] if order.findings or order.comment_id is not None else []
    named += ["notice"] if order.notice else []
    if order.refused:
        rows = "\n".join("\t".join(row) for row in sorted(order.refused))
        named += ["refused", hashlib.sha256(rows.encode()).hexdigest()[:12]]
    return "_".join(named)


def _new(before: machine.Order | None, after: machine.Order | None) -> bool:
    """`after` is another job than `before`."""
    return after is not None and (before is None or after.id != before.id)


def wake(
    connection: Connection,
    task: TaskRow,
    state: machine.State,
    now: datetime,
    *,
    wait: timedelta,
    online_seconds: int,
    effects: Effects,
    leads: bool,
    once: Once | None = None,
) -> machine.State:
    """Start a main session for a job no session takes (module docstring, `wake`): the job is not delivered, and the
    task's main session is `gone` - one the hub started for a job of the task for at least `wait` (`_one_wake`) - or it
    rests beside the job for `machine.TAKE_WAIT`, or its turn hangs (`hung`), and is replaced (`untaken.replaced`,
    ADR-3370, ADR-4700); what keeps the hub from that is on the job (`Order.held`), and no longer once the session is
    gone. The hung turn and that name hold only while the hub `leads`, as this pass read the setting: a job keeps the
    setting of its order (`Order.leads`) also after it is off. All of it is read
    before a lock is taken: most passes start nothing, and the task's row brings the global audit lock with it, which
    every audited request waits for. Only when a start is due are the task's prompt lock and row taken and the newest
    main session read again under them; another one than before leaves the start to the next pass. A task
    closed in the meantime gets no start (a closed task is a person's decision, which ADR-1517's start would reopen and
    the sweep never takes). The start is ADR-1517's
    (`agent_hub.openpulls.store.start_main`, reason `platform_open_pull`), whose guard leaves a task in this mode to
    this driver (its rule 2); the task's prompt lock and row are only tried, never waited for (ADR-1191 section 3), and
    the next pass tries again. Returns the state with the started session on the job (`Order.woken`), else with the time
    since when the resting one could take it (`untaken.able`)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pull request areas
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - as above

    order = state.order
    if order is None or order.delivered_at is not None:
        return state
    once = once or Once()
    main = once(newest_main, connection, task.id)
    if main is not None and main[3] is not None and order.at > in_ms(main[3]):
        wait = machine.start_wait(order)  # ordered after that session ended or came to rest: its end says nothing of it
    bound, stuck = max(machine.TAKE_WAIT, wait), False
    if main is None or gone(main, now):
        order = replace(order, held=None)  # what it named was the session's
        due = main is None or main[3] is None or main[3] <= now - wait
    elif stuck := leads and once(hung, connection, main, now):
        due = True
    else:
        order = untaken.able(
            connection, task, main, order, now, bound=bound, online_seconds=online_seconds, leads=leads, once=once
        )
        due = untaken.ripe(connection, main, order, now, bound=bound, online_seconds=online_seconds)
    if order != state.order:
        state = replace(state, order=order)
    if not due:
        return state
    # the session read once more under the locks (as `contexts.watch._wake` and ADR-1517's guard): a person's prompt
    # that started a session in the meantime holds the prompt lock or has committed it, so no second session follows
    if not openpulls.prompt_lock(connection, task.id) or not watch._task_free(connection, task.id, write=True):
        return state
    locked = cast(TaskRow, lock_task(connection, task.id))  # the hub deletes no task (E-66), and the row is free
    if locked.state == "closed" or newest_main(connection, task.id) != main:
        return state  # a closed task is a person's decision: the sweep never takes one, and a start never reopens it
    session: UUID | None
    if main is None or gone(main, now):
        session = openpulls.start_main(connection, locked, now, online_seconds, effects)
    else:
        found = untaken.replaced(
            connection,
            locked,
            main,
            order,
            now,
            bound=bound,
            online_seconds=online_seconds,
            effects=effects,
            leads=leads,
            hung=stuck,
        )
        if isinstance(found, str):
            return replace(state, order=replace(order, held=found))
        session = found
    return state if session is None else replace(state, order=_started_for(order, session))


Kept = dict[str, dict[str, Any]]


def _others_of(stored: dict[str, Any]) -> tuple[Kept, Kept, Kept]:
    """The driver state's `others`, taken out of `stored`: all of them, the machine's other pull requests by `key_of`,
    and the hand-backs by `hand_key` (the addendum "The hand-back"). `others` that are no object hold none."""
    others_kept = stored.pop(OTHERS, None)
    entries = others_kept if isinstance(others_kept, dict) else {}
    found = {key: value for key, value in entries.items() if isinstance(value, dict)}
    handed = {key: value for key, value in found.items() if key.startswith(HANDED)}
    return found, {key: value for key, value in found.items() if key not in handed}, handed


def stored_of(text: str) -> dict[str, Any]:
    """The driver state from its JSON `text` in the database (an object by the check of `hub.task_mode`), for a switch
    of the mode. A number of `jsonb` may have more digits than Python reads, which would fail the whole state, or be a
    fraction Python reads as infinity, which the database refuses when the state is kept again: each is None here, and
    so is what lies deeper than `_DEEPEST`, so it costs at most the state it is in."""
    return cast(dict[str, Any], json.loads(_shallow(text), parse_int=_integer, parse_float=_fraction))


_DEEPEST = 50
"""How many objects and arrays of a driver state may lie in each other: the hub writes fewer than ten, `jsonb` takes
thousands, and Python fails on those with a `RecursionError` for the whole state."""
_STRING_OR_BRACKET = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[\[\]{}]')


def _shallow(text: str) -> str:
    """The JSON `text` with null for each object and array that lies deeper than `_DEEPEST`."""
    parts: list[str] = []
    depth = begun = 0
    for found in _STRING_OR_BRACKET.finditer(text):
        sign = found[0]
        if sign in ("{", "["):
            depth += 1
            if depth == _DEEPEST + 1:
                parts += [text[begun : found.start()], "null"]
        elif sign in ("}", "]"):
            if depth == _DEEPEST + 1:
                begun = found.end()
            depth -= 1
    return "".join([*parts, text[begun:]])


def _integer(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:  # more digits than `sys.get_int_max_str_digits`
        return None


def _fraction(text: str) -> float | None:
    found = float(text)
    return found if math.isfinite(found) else None


def resumed(stored: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The driver state the machine goes on from when the hub leads the task's pull requests again after it had ended
    the mode itself (`agent_hub.modes.store.switch_on`): what it knows of each pull request stays, so a review that
    still runs is not ordered a second time, and only a job no session got yet is withdrawn (`machine.handed_over`,
    `same`). Each state keeps its time (`_kept_at`), so one another task drove further meanwhile is still the newer one
    (`_taken_from`). The hand-backs stay as they are, and so does a state the machine cannot read; one it cannot go on
    from (a count that is no number reads, and fails where a round is taken back) loses only its job no session got.
    Neither stops another one or the mode; the failures are counted anew (`failing`)."""

    def again(value: dict[str, Any]) -> dict[str, Any]:
        state = failing.readable(value)
        if state is None:
            return value
        try:
            after = machine.handed_over(state, now, same=True)
            return value if after == state else {**after.json(now), "at": _kept_at(value)}
        except Exception as failed:  # whatever is wrong with it, as `failing.readable`; nothing here asks the database
            LOG.warning("coordinator kept state not gone on from: %s", type(failed).__name__)  # its text names values
        if state.order is None or state.order.delivered_at is not None:
            return value
        # no session may get the job of before (`agent_hub.notices.coordinator.listed`): the head is observed again
        return {**value, "step": machine.OBSERVE, "order": None, "wait_reason": None}

    own = {key: value for key, value in stored.items() if key != FAILED}
    others_kept, pulls, _handed_backs = _others_of(own)
    kept = {**others_kept, **{key: again(value) for key, value in pulls.items()}}
    return {**(again(own) if own else own), **({OTHERS: kept} if kept else {})}


def _auditable(task: TaskRow, details: Sequence[dict[str, Any]], now: datetime) -> list[AuditRow]:
    """The hub's rows `task.mode_driver` of a switch of the mode with the `details` that kept states gave. The state is
    JSON that `machine.State.of` takes as it is stored, and a row the audit refuses undoes the whole switch: so the
    audit's own check (`validate_row`) judges each row here, and one it refuses is logged and left out alone. Nothing
    else of the append is caught."""
    found: list[AuditRow] = []
    for detail in details:
        row = audit_row(HUB, "task.mode_driver", task, now, detail=detail)
        try:
            validate_row(row)
        except AuditRowInvalid as refused:  # its text names the field, never the value
            LOG.warning("coordinator task=%s kept state without its audit row: %s", task.id, refused)
            continue
        found.append(row)
    return found


def _nameable(task: TaskRow, state: machine.State, now: datetime) -> bool:
    """Whether the kept `state` names its pull request: its head and number as the audit takes them (`_auditable`), also
    the number of the task's newest one, which its rows leave out, and a repository that is a text where there is one,
    since the three are compared with the open pull requests (`went_on`)."""
    repo: object = state.repo
    named = {"mode": MODE, "step": machine.OBSERVE, "head": state.head, "number": state.number}
    return isinstance(repo, str | None) and bool(_auditable(task, [named], now))


def _kept_pulls(task: TaskRow, stored: dict[str, Any], now: datetime) -> list[tuple[dict[str, int], machine.State]]:
    """The pull requests the machine drives by the driver state `stored`, each with the `extra` of its audit rows
    (`_rows`): the number of every one but the task's newest, as the contract of the rows has it. Left out are a task
    without facts (`start`), a closed one, the hand-backs, a state the machine cannot read and one that names no pull
    request (`_nameable`): none of them stops the switch of the mode, and the others keep their rows."""
    own = {key: value for key, value in stored.items() if key != FAILED}
    _all, pulls, _handed_backs = _others_of(own)
    found: list[tuple[dict[str, int], machine.State]] = []
    for beside, value in [(False, own), *((True, pulls[key]) for key in sorted(pulls))]:
        state = failing.readable(value)
        if state is None or state.step in (machine.START, machine.CLOSED) or not _nameable(task, state, now):
            continue
        found.append(({"number": cast(int, state.number)} if beside else {}, state))
    return found


def end_rows(task: TaskRow, stored: dict[str, Any], now: datetime) -> list[AuditRow]:
    """The hub's own rows of the end of the mode, whoever ended it (`agent_hub.modes.store.switch_off`, which appends
    them with its own row): one for each pull request the hub kept, with the step `observe` and the head, without a job
    or a reason. So whoever reads the rows alone (`figures`) sees that its job is withdrawn and that nobody names a
    reason of a wait from now on."""
    ends = [
        {"mode": MODE, "step": machine.OBSERVE, "head": state.head, **extra}
        for extra, state in _kept_pulls(task, stored, now)
    ]
    return _auditable(task, ends, now)


_OPEN_HEADS = (
    "SELECT DISTINCT r.full_name, p.number, p.head_sha FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE ct.task_id = %s AND p.state = 'open' AND r.full_name IS NOT NULL"
)
"""The open pull requests of the task with their present heads (`went_on`), by the index `core_pull_task_task`."""


def went_on(connection: Connection, task: TaskRow, stored: dict[str, Any], now: datetime) -> None:
    """The machine goes on from the state `stored` (`resumed`): the reason of each wait that stands is named again after
    the rows of `end_rows`, since a decision writes a reason only when it changes (`_rows`). A pull request that ended
    or got a new head while the mode was off waits for something else now: the next decision names it. A reason the
    audit refuses, for example one of a newer hub after its rollback, is left out (`_auditable`)."""
    named: list[tuple[tuple[str | None, int | None, str | None], list[AuditRow]]] = []
    for extra, state in _kept_pulls(task, stored, now):
        unnamed = replace(state, wait_reason=None, wait_code=None, wait_read=())
        reasons = _auditable(task, _rows(unnamed, state, extra=extra, started=False)[0], now)
        if reasons:
            named.append(((state.repo, state.number, state.head), reasons))
    if named:
        stands = {tuple(row) for row in connection.execute(_OPEN_HEADS, (task.id,)).fetchall()}
        rows = [row for key, reasons in named if key in stands for row in reasons]
        if rows:
            append_audits(connection, rows)


def _kept_at(value: Mapping[str, Any]) -> str:
    """The time of a kept state (`machine.State.json`): when the machine last decided a change of it. Its text compares
    as the time does (`format_time`); empty for a state without one, which is the oldest."""
    return str(value.get("at") or "")


_KEPT_ELSEWHERE = (
    " FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " JOIN hub.core_pull_task ot ON ot.repo_id = ct.repo_id AND ot.number = ct.number AND ot.task_id <> ct.task_id"
    f" JOIN hub.task_mode om ON om.task_id = ot.task_id AND om.mode = '{MODE}' JOIN hub.task o ON o.id = om.task_id"
    " CROSS JOIN LATERAL (SELECT CASE WHEN om.driver_state ->> 'repo' = r.full_name"
    f" AND om.driver_state ->> 'number' = ct.number::text THEN om.driver_state - '{OTHERS}'"
    f" ELSE om.driver_state -> '{OTHERS}' -> (r.full_name || '#' || ct.number) END AS state) s"
    " WHERE ct.task_id = %(task)s AND p.state = 'open' AND s.state ->> 'head' = p.head_sha"
)
"""The states other tasks keep of the open pull requests of the task at exactly their present head, also a task that is
closed or left the mode, by the indexes `core_pull_task_task` and `core_pull_task_pull`."""
_ELSEWHERE = (
    "SELECT DISTINCT ON (r.full_name, ct.number) r.full_name, ct.number, s.state"
    + _KEPT_ELSEWHERE
    + " ORDER BY r.full_name, ct.number, coalesce(s.state ->> 'at', '') DESC"
)
"""The newest of them for each pull request (`_elsewhere`)."""
_AWAITED = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.core_repo r ON r.id = ct.repo_id"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number WHERE ct.task_id = %(task)s"
    " AND r.full_name = %(repo)s AND ct.number = %(number)s AND p.state = 'open' AND p.head_sha = %(head)s"
    f" AND {_TASK_LINK}{UNHANDED} AND NOT (true{SOLE}))"
    f" AND NOT EXISTS (SELECT 1{_KEPT_ELSEWHERE} AND r.full_name = %(repo)s AND ct.number = %(number)s"
    " AND om.state = 'on' AND o.state <> 'closed' AND coalesce(s.state ->> 'at', '') >= %(at)s)"
)
"""Another task drives the open pull request of the task now (`SOLE`) and has not taken its state over yet: an older one
that task kept from an earlier time says nothing of it."""


def _elsewhere(connection: Connection, task_id: UUID) -> Kept:
    """The newest state another task keeps of each open pull request of the task at its present head, by `key_of`
    (`_ELSEWHERE`), read once per decision."""
    rows = connection.execute(_ELSEWHERE, {"task": task_id}).fetchall()
    return {key_of(str(repo), int(number)): state for repo, number, state in rows}


def _taken_from(
    elsewhere: Kept, found: machine.Facts, own: Mapping[str, Any] | None, now: datetime, *, over: bool = False
) -> machine.State | None:
    """The state of a pull request another task drove at this very head before (`elsewhere`; ADR-1417 addendum "The way
    back"), handed over (`machine.handed_over`), so a review of the head that was ordered is never ordered a second time
    for this task: for one the task drives for the first time, and for one it drove before while the other task drove it
    further since, so its `own` kept state is the older one (`_kept_at`; one without a pull request is none). None
    without such a state. One the machine cannot read fails this pull request alone and, once it is given up (`over` as
    for `_from`), is taken over as `machine.rebuilt` reads it."""
    other = elsewhere.get(key_of(found.repo, found.number))
    if other is None or other.get("head") != found.head:
        return None
    if own and own.get("number") is not None and _kept_at(other) <= _kept_at(own):
        return None
    state = _from(other, over=over)
    return machine.handed_over(machine.rebuilt(other, found, now) if state is None else state, now)


def _awaited(connection: Connection, task_id: UUID, value: Mapping[str, Any]) -> bool:
    """The kept state `value` of a pull request another task drives now waits for that task to take it over
    (`_AWAITED`): kept until then, else the pass of this task, when it comes first, would drop what the other one is to
    go on from. A new head ends it."""
    named = {"task": task_id, "at": _kept_at(value), **{key: value.get(key) for key in ("repo", "number", "head")}}
    return bool(cast(tuple[bool], connection.execute(_AWAITED, named).fetchone())[0])


def _begun(
    connection: Connection, task_id: UUID, stored: dict[str, Any], newest: str | None, kept: Kept
) -> tuple[dict[str, Any], bool]:
    """The kept state the task's newest pull request (`newest`, its key) is decided from, and whether it is another one
    than `stored`: the one of `_swapped`, or, for a task that has none left because another one drives its last one,
    the start - its state goes among the others (`kept`, changed in place) until it is taken over (`_closed`). It moves
    as it is stored, so also one the machine cannot read (`failing`)."""
    value, swapped = _swapped(stored, newest, kept)
    repo, number, head = value.get("repo"), value.get("number"), value.get("head")
    if newest is not None or not (isinstance(repo, str) and isinstance(number, int) and isinstance(head, str)):
        return value, swapped
    if value.get("step") == machine.CLOSED or not _awaited(connection, task_id, value):
        return value, swapped
    kept[key_of(repo, number)] = value
    return {}, True


def _of_other(
    found: machine.Facts, kept: Kept, elsewhere: Kept, now: datetime, *, over: bool = False
) -> tuple[machine.State | None, bool, bool]:
    """The state another open pull request of the task is decided from (None: its own one cannot be read and is given
    up, `over` as for `_from`), whether one was kept, and whether it is the one of the task that drove it before
    (`_taken_from`) and not the task's own."""
    own = kept.get(key_of(found.repo, found.number))
    taken = _taken_from(elsewhere, found, own, now, over=over)
    if taken is not None:
        return taken, True, True
    return _from(own, over=over), own is not None, False


def _kept_as(item: Decision, stored_others: Kept, now: datetime) -> dict[str, Any]:
    """What the driver state's `others` keeps of the decision: an unchanged state of the task's own as it is stored; one
    kept for the task that drives the pull request now with its own time (`Decision.at`), so it never looks newer than
    it is."""
    if item.key in stored_others and item.after == item.before and not (item.taken or item.anew):
        return stored_others[item.key]
    return {**item.after.json(now), **({} if item.at is None else {"at": item.at})}


def _swapped(stored: dict[str, Any], newest: str | None, kept: Kept) -> tuple[dict[str, Any], bool]:
    """The kept state to decide the task's newest pull request (`newest`, its key; None: the hub keeps none) from, and
    whether a newer pull request became the task's: the one before keeps its own state among the others (`kept`,
    changed in place), and a pull request kept there before goes on from its own, any other one starts from its own
    empty state - its rounds are its own, never those of the pull request before (the addendum "Every open pull
    request"); a closed one too: its carried runs count for its merged head (`carry.covered`). It moves as it is
    stored, so also one the machine cannot read (`failing`). A state that names no pull request is the start (`_begun`):
    the newest one goes on from what is kept of it among the others, for example parked for a task that never took it
    over, and nothing is lost of the start."""
    repo, number = stored.get("repo"), stored.get("number")
    named = key_of(repo, number) if isinstance(repo, str) and isinstance(number, int) else None
    if newest is None or named == newest or (named is None and newest not in kept):
        return stored, False
    if named is not None:
        kept[named] = stored
    return kept.pop(newest, None) or {}, True


def _newest_decision(
    connection: Connection,
    task_id: UUID,
    pull: Any,
    value: dict[str, Any],
    now: datetime,
    *,
    switches: Switches | None,
    org: UUID,
    leads: bool,
    once: Once,
    elsewhere: Kept,
    alone: bool,
    over: bool,
) -> Decision:
    """The decision of the task's newest pull request (`pull`, its row of `_PULL`; None: the hub keeps none) from its
    kept state `value`, or from the newer one of the task that drove it before (`elsewhere`, `_taken_from`); one left
    `alone` (`step`) keeps it. `over` as for `_from`."""
    read = None if pull is None else facts(connection, task_id, switches, now, org, leads=leads, pull=pull, once=once)
    found = None if read is None else read[0]
    taken = None if found is None else _taken_from(elsewhere, found, value, now, over=over)
    was = _from(value, over=over) if taken is None else taken
    before = machine.rebuilt(value, found, now) if was is None else was
    after = before
    if not alone:
        why = start_reason_of(connection, task_id) if found is None else machine.NO_WHY
        after = machine.decide(found, before, now, lambda: UUID(uuid7()), why)
    decision = _decision(None, {}, was, after, start=before, found=found)
    return replace(decision, taken=taken is not None)


def _from(value: dict[str, Any] | None, *, over: bool) -> machine.State | None:
    """The kept state `value` to decide from; None for one the machine cannot read and gives up (`over`,
    `failing.Failures.over`), before that its error: the pull request keeps it as it is stored."""
    try:
        return failing.state_of(value)
    except failing.Unread:
        if not over:
            raise
        return None


def _other_decision(
    key: str,
    read: Callable[[], tuple[machine.Facts, UUID | None]],
    kept: Kept,
    elsewhere: Kept,
    now: datetime,
    *,
    alone: bool,
    over: bool,
) -> Decision | None:
    """The decision of another open pull request of the task with its own state in `kept` or the one of the task that
    drove it before (`_of_other`; neither: seen for the first time), its rows naming its number; one left `alone`
    (`step`) keeps that state, and none is kept of it yet when there is none. None too: seen first while its session's
    turn runs, kept from a decision that judges it (`first_seen`). `over` as for `_from`."""
    found = read()[0]
    was, known, taken = _of_other(found, kept, elsewhere, now, over=over)
    start = machine.rebuilt(kept.get(key) or {}, found, now) if was is None else was
    decided: machine.State | None = start
    if not alone:
        decided = machine.decide(found, start, now, lambda: UUID(uuid7()))
    if not known:
        decided = None if alone else first_seen(cast(machine.State, decided), found)
    if decided is None:
        return None
    decision = _decision(key, {"number": found.number}, was, decided, start=start, found=found)
    return replace(decision, taken=taken)


def _backs(
    connection: Connection,
    task_id: UUID,
    handed: Kept,
    now: datetime,
    main: Newest,
    *,
    running: Callable[[machine.State], bool],
    leads: bool,
    once: Once,
    unread: Collection[str],
    failures: failing.Failures,
) -> tuple[list[Decision], list[Decision]]:
    """The hand-backs of the pass (`hand_backs`), and the kept ones that dropped out of it and still hold
    (`_held_backs`). What they share fails for all of them (`HANDED`), what one reads for itself for it alone."""
    found = hand_backs(connection, task_id, handed, now, main, failures=failures, leads=leads, unread=unread, once=once)
    return found, _held_backs(handed, {*failures.found, *(item.key for item in found)}, running, failures)


def _named(key: str, failures: failing.Failures) -> bool:
    """Whether the key of a kept state names a pull request (`pull_of`). A malformed one costs its entry alone: like a
    state the machine cannot read it stays as it is stored, is counted, and is dropped once it is given up
    (`failing.Failures.unread`), because no pull request goes on from it."""
    try:
        pull_of(key)
    except ValueError as error:
        unread = failing.Unread()
        unread.__cause__ = error
        failures.unread(key, unread)
        return False
    return True


def _left(
    kept: Kept,
    failures: failing.Failures,
    now: datetime,
    *,
    newest: str | None,
    running: Callable[[machine.State], bool],
    states_of: Callable[[Collection[str]], dict[str, str]],
    close: Callable[[str, machine.State | None, dict[str, Any], str | None], Decision | None],
) -> tuple[list[Decision], set[str]]:
    """The decisions of the kept pull requests that are open no more (`kept`, `step`), and the keys that hold a
    hand-back. One whose delivered job's turn may still run stays as it was with its own time (`Decision.at`) and holds
    (`_one_job`'s rule); an undelivered job of a closed pull request is never handed (its `closed` ends it), and a kept
    state of the task's newest pull request (`newest`) beside its own holds nothing. Each other one is decided by
    `close` (`_closed`) from its state in the hub, asked in one statement (`_states_of`), also one whose kept state is
    given up (`failing`). One long closed is not asked about (`_long_closed`): only its marker stays (`_marker`), or its
    whole state when the hub carried its reviews over, which count for its merged head (`carry.covered`). One reopened
    meanwhile that keeps an undelivered job (`_closed`) holds a hand-back too. One under a malformed key is left out
    (`_named`)."""
    kept = {key: value for key, value in kept.items() if _named(key, failures)}
    states = failures.read(kept)
    holds = failures.each(
        {key: partial(running, state) for key, state in states.items() if key != newest and _delivered(state)}
    )
    busy = {key for key, runs in holds.items() if runs}
    found: list[Decision | None] = []
    asked: list[str] = []
    for key in kept.keys() - failures.found.keys():
        state = states.get(key)
        if state is None or not (key in busy or _long_closed(state, now)):
            asked.append(key)
            continue
        after = state if key in busy or state.carry else _marker(state)
        at = _kept_at(kept[key]) if key in busy else None
        found.append(Decision(key, {"number": pull_of(key)[1]}, state, after, at=at))
    known = states_of(asked)
    ends = {key: partial(close, key, states.get(key), kept[key], known.get(key)) for key in asked}
    ended = failures.each(ends)
    busy |= {key for key, item in ended.items() if item is not None and item.after.waiting}
    found += ended.values()
    return [item for item in found if item is not None], busy


def _holding(
    failures: failing.Failures, base: dict[str, Any], name: str, raw: Kept, running: Callable[[machine.State], bool]
) -> set[str | None]:
    """The keys (`Decision.key`) of the pull requests that failed in this pass and hold a hand-back (`_one_job`): the
    kept state of each, `base` of the task's newest one (`name`) and `raw` of the others, stays as it is, so its job is
    handed over or runs as before. One that cannot be read, or whose turn cannot be, holds as if it had one."""
    held: set[str] = set()
    reads: dict[str, Callable[[], bool]] = {}
    for key in failures.found:
        value = base if key == name else raw.get(key)
        if not value:
            continue  # nothing is kept of it yet, or it is no pull request (`HANDED`)
        state = failing.readable(value)
        if state is None or state.waiting:
            held.add(key)
        elif state.order is not None:
            reads[key] = partial(running, state)
    runs = failures.each(reads)
    held |= {key for key in reads if runs.get(key, True)}
    return {None if key == name else key for key in held}


def _turn_taken(
    failures: failing.Failures,
    base: dict[str, Any],
    name: str,
    raw: Kept,
    *,
    ended: Collection[Decision],
    now: datetime,
) -> bool:
    """A pull request whose decision does not reach the queue may have the turn for the heavy runs of the task, so its
    kept state is asked (`heavyqueue.keeps`): one that failed in this pass (`base`, `name` and `raw` as for `_holding`),
    and one of those that are open no more (`ended`, `_left`) that keeps its job - it was opened again meanwhile, or its
    job's turn may still run. One decided `closed` has no job. One that failed and cannot be read counts as one that has
    the turn, until it is given up (`failing.Failures.over`)."""
    if any(heavyqueue.keeps(item.after, now) for item in ended):
        return True
    for key in failures.found:
        value = base if key == name else raw.get(key)
        if not value or key.startswith(HANDED):  # a hand-back never has a job for the heavy runs
            continue
        state = failing.readable(value)
        if not failures.over(key) if state is None else heavyqueue.keeps(state, now):
            return True
    return False


def _failed_rows(failures: failing.Failures, own: dict[str, Any], newest: str, kept: Kept) -> list[dict[str, Any]]:
    """The details of the audit rows of the failures that reached `failing.LIMIT` with this pass: the step the pull
    request stays in, the class of the error, and the number of one besides the task's newest (`own`, under the key
    `newest`): the one its key names, that of a hand-back or of a malformed key the one its kept state names, if any.
    What belongs to the whole task (`failing.SHARED`, `given.KEY`) names the step of the newest one."""
    rows: list[dict[str, Any]] = []
    for key in failures.reached:
        mine = key in (newest, failing.SHARED, given.KEY)
        value = own if mine else kept.get(key, {})
        kept_step, number = value.get("step"), value.get("number")
        with suppress(ValueError):
            number = pull_of(key)[1]
        rows.append(
            {
                "mode": MODE,
                "step": kept_step if isinstance(kept_step, str) and kept_step in _STEPS else machine.START,
                "reason": failing.STEP_FAILED,
                "error": failures.found[key]["error"],
                **({"number": number} if not mine and type(number) is int and number > 0 else {}),
            }
        )
    return rows


_STEPS = frozenset({*machine.STEPS, machine.HANDED_BACK, machine.CLOSED})
"""The steps a kept state may name in an audit row; what an unreadable one names instead is none."""


def failed(connection: Connection, task_id: UUID, now: datetime, error: Exception) -> None:
    """Count a failure of the whole decision (`failing.SHARED`), whose transaction was rolled back: in the caller's own
    one, on the state as that decision found it. The next decision that ends clears it."""
    row = connection.execute(ROW, (task_id, MODE)).fetchone()
    if row is None:
        return
    now, stored = in_ms(now), dict(row[0] or {})
    failures = failing.Failures.of(connection, task_id, stored.get(FAILED), now)
    failures.count(failing.SHARED, error)
    found = {**failures.kept, **failures.found}
    if found == failures.kept:
        return
    task = TaskRow(*row[1:])
    modes.keep_hub_driver(connection, task, MODE, {**stored, FAILED: found}, now=now)
    rows = _failed_rows(failures, stored, failing.NEWEST, {})
    if rows:
        append_audits(connection, [audit_row(HUB, "task.mode_driver", task, now, detail=detail) for detail in rows])


def _told(decisions: list[Decision], *, hangs: bool) -> tuple[list[dict[str, Any]], bool]:
    """The details of the audit rows of the `decisions` of a pass (`_rows`; `hangs`: a session was started because the
    turn of the one before hung), and whether a device is told of a job."""
    rows: list[dict[str, Any]] = []
    told = False
    cause = machine.TURN_HUNG if hangs else SESSION_ENDED
    for item in decisions:
        more, new = _rows(item.before, item.after, extra=item.extra, started=item.started, cause=cause)
        rows, told = rows + more, told or new
    return rows, told


def _others_after(
    decisions: list[Decision], stored_others: Kept, raw: Kept, now: datetime, *, failures: failing.Failures
) -> Kept:
    """What the driver state's `others` keeps after the `decisions` of a pass (`_kept_as`): an unchanged state as it is
    stored, and of the states before it (`raw`) those whose pull request or hand-back failed."""
    found: Kept = {item.key: _kept_as(item, stored_others, now) for item in decisions if item.key is not None}
    for key, value in raw.items():  # one that failed keeps its old state, unless its decision stands (a failed wake)
        if key in failures.found or (key.startswith(HANDED) and HANDED in failures.found):
            found.setdefault(key, value)
    return found


def _still_unread(failures: failing.Failures, kept: Kept) -> None:
    """The states the pass keeps as they are stored (`kept`, by their key in `failures`) that cannot be read: one given
    up stays given up (`failing.Failures.still`), for example a hand-back whose new job waits for another one's
    (`_one_job`). Else its wait would begin again."""
    for key, value in kept.items():
        if failing.readable(value) is None:
            failures.still(key)


def step(
    connection: Connection,
    task_id: UUID,
    now: datetime,
    switches: Switches | None,
    *,
    online_seconds: int | None = None,
    effects: Effects | None = None,
    left_alone: Collection[str] = (),
    counted: Count | None = None,
) -> Stepped | None:
    """One decision of the task (module docstring); None when nothing changed or another transaction holds the row.
    With `online_seconds` and `effects` a job no session can take starts a main session (`wake`). Whether the hub leads
    the pull requests of the task's workgroup is read once, with the mode's row (`STEP_ROW`), and holds for every pull
    request of the decision; so is everything else the decisions of its pull requests share (`Once`). The open pull
    requests `left_alone` (`key_of`) keep their state as it is, and `counted` counts the task and those whose facts were
    read."""
    row = connection.execute(STEP_ROW, (task_id, MODE)).fetchone()
    if row is None:
        return None
    now = in_ms(now)
    stored: dict[str, Any] = dict(row[0] or {})
    # each part of one pull request goes through `failures`: one that raises keeps its old state, the others go on
    failures = failing.Failures.of(connection, task_id, stored.pop(FAILED, None), now)
    stored_others, kept, handed = _others_of(stored)
    task, leads, once = TaskRow(*row[1:7]), bool(row[7]), Once(counted)
    once.count.tasks += 1
    pull = connection.execute(_PULL, (task_id,)).fetchone()
    newest = None if pull is None else key_of(str(pull[1]), int(pull[2]))
    # a turn that hangs is over for a hand-back too; read for all of them, so a failure of it is the task's (`failed`)
    main, hangs = _judged_main(connection, task_id, now, leads=leads, once=once)
    # what other tasks keep of the task's open pull requests, in one read; each takes its own over in its own part
    elsewhere = {} if newest is None else _elsewhere(connection, task_id)
    base, swapped = _begun(connection, task_id, stored, newest, kept)
    raw = {**kept, **handed}
    # a state without a job wakes nothing (`wake`), so a task without facts passes them too: its hand-back may wake
    wakes = {"online_seconds": online_seconds, "effects": effects, "leads": leads, "once": once}
    # every pull request is read and decided first; then the one wake of the pass, the state's write and the audit
    # rows: a start audits its session (`sessions.lifecycle`), so no read follows it (ADR-1191 section 3)
    name = newest or failing.NEWEST
    first = partial(_newest_decision, connection, task_id, pull, base, now, switches=switches, org=row[2], leads=leads)
    actions: dict[str, Callable[[], Decision | None]] = {
        name: partial(first, once=once, elsewhere=elsewhere, alone=newest in left_alone, over=failures.over(name))
    }
    # every other open pull request of the task: decided with its own state, its rows naming its number
    if newest is not None:
        for key, read in others(connection, task_id, switches, now, newest, leads=leads, once=once).items():
            other = partial(_other_decision, key, read, kept, elsewhere, now)
            actions[key] = partial(other, alone=key in left_alone, over=failures.over(key))
    decisions = [item for item in failures.each(actions).values() if item is not None]
    # every pull request the task takes part in that the machine gives no job for: one hand-back each, after the
    # machine's own decisions, so a job of the machine comes first (`_one_job`)
    running = partial(_running, connection, now=now)
    whole = {key: handed[key] for key in failures.read(handed)}
    back = partial(_backs, connection, task_id, whole, now, main, running=running, leads=leads, once=once)
    # one whose kept hand-back is given up is neither: its place is a new one (`hand_backs`)
    part = {HANDED: partial(back, unread=handed.keys() & failures.found.keys(), failures=failures)}
    backs, held = failures.each(part).get(HANDED, ([], []))
    # a kept pull request that is no longer open: its own decision `closed`, audited with its number, and kept - but
    # while its delivered job's turn may still run it stays as it was and holds a hand-back (`_one_job`'s rule); one
    # that failed keeps its state below
    seen = {item.key for item in decisions} | failures.found.keys()  # a hand-back is no kept pull request
    ended, busy = _left(
        {key: value for key, value in kept.items() if key not in seen},
        failures,
        now,
        newest=newest,
        running=running,
        states_of=partial(_states_of, connection, task_id),
        close=partial(
            _closed,
            connection=connection,
            task_id=task_id,
            switches=switches,
            now=now,
            newest=newest,
            leads=leads,
            once=once,
        ),
    )
    holds = busy | {item.key for item in held} | _holding(failures, base, name, raw, running)
    # the keys the pass keeps after the swap (`_swapped` puts the pull request before into `kept`): a decision of one of
    # them whose new job must wait keeps its state, it is never dropped
    turn = _HeavyTurn(now, _turn_taken(failures, base, name, raw, ended=ended, now=now)) if leads else None
    decisions = _followed(
        _one_job(decisions + backs, set(raw), running, holds, name=name, failures=failures, turn=turn)
    )
    decisions = _closing_records(connection, task.id, decisions, switches, now, name=name, failures=failures)
    _log_silent(task_id, decisions)
    decisions = _acted(connection, task, decisions, now, wakes, leads=leads, name=name, failures=failures)
    rows, told = _told(decisions + ended + held, hangs=hangs)
    others_after = _others_after(decisions + ended + held, stored_others, raw, now, failures=failures)
    own = next((item for item in decisions if item.key is None), None)
    _still_unread(failures, others_after if own is not None else {**others_after, name: base})
    # and one to take over, which another task keeps, when this pass failed for its pull request in another way
    _still_unread(failures, {key: value for key, value in elsewhere.items() if key in failures.found})
    moved = swapped or (own is not None and (own.anew or own.taken or own.after != own.before))
    if not moved and others_after == stored_others and failures.found == failures.kept:
        return None
    if own is not None and (moved or not base):
        base = own.after.json(now)
    state = {**base, **{key: value for key, value in ((OTHERS, others_after), (FAILED, failures.found)) if value}}
    modes.keep_hub_driver(connection, task, MODE, state, now=now)
    # the audit rows of every pull request of the decision last and together, after every read and the write: the global
    # audit lock is taken here and held until the commit alone
    rows += _failed_rows(failures, base, name, raw)
    if rows:
        append_audits(connection, [audit_row(HUB, "task.mode_driver", task, now, detail=detail) for detail in rows])
    # a new job, or one offered again once it became overdue, is told to the device of the newest main session
    return Stepped(str(base.get("step") or machine.START), main[2] if main is not None and told else None)


def _log_silent(task_id: UUID, decisions: list[Decision]) -> None:
    """An error in the hub's log for every pull request that began to wait without a named reason (`machine.SILENT`) and
    for every one whose review job or light checks became late (`machine.State.late`); the audit rows name the reasons
    `silent`, `review_late` and `light_late` as well (`_rows`)."""
    for item in decisions:
        pull = f"{item.after.repo}#{item.after.number}"
        if item.after.wait_reason == machine.SILENT and item.before.wait_reason != machine.SILENT:
            LOG.error("coordinator task=%s pull=%s step=%s waits without a reason", task_id, pull, item.after.step)
        if _became_late(item.before, item.after):
            late = _LATE.get(cast(str, item.after.late), REVIEW_LATE)
            LOG.error("coordinator task=%s pull=%s %s cause=%s", task_id, pull, late, item.after.late)


REVIEW_LATE, LIGHT_LATE = "review_late", "light_late"
"""The audit reasons of a late start (`machine.State.late`): the head's review job, or its light checks after a clean
Review 1."""
_LATE = {machine.LIGHT_MISSING: LIGHT_LATE}


def _became_late(before: machine.State, after: machine.State) -> bool:
    """The start of the pull request's head became late with this decision (logged and audited once)."""
    return after.late is not None and (before.late is None or before.head != after.head)


def _closing_records(
    connection: Connection,
    task_id: UUID,
    decisions: list[Decision],
    switches: Switches | None,
    now: datetime,
    *,
    name: str,
    failures: failing.Failures,
) -> list[Decision]:
    """The hub's closing record of each head the pass closed (`agent_hub.records.hub_records.closing`) - by a new
    closing job, or without one while the hub leads (`_closed_now`) -, in the transaction that keeps the state, while
    `pull_records` and `pull_records_closing` are on: one statement per closed head, at most one per pull request of
    the task; a head that has its closing record already gets none. The decisions without those whose record failed: the
    head is closed, with a job that names the record or without one, only together with it. `name` is the key of the
    task's newest pull request in `failures`."""
    if not kinds.stored(switches, "closing"):
        return decisions
    records: dict[str, Callable[[], object]] = {}
    for item in decisions:
        carried = _closed_now(item)
        if carried is not None and item.after.repo is not None and item.after.number is not None:
            records[item.key or name] = partial(
                hub_records.closing,
                connection,
                task=task_id,
                repo=item.after.repo,
                number=item.after.number,
                head=cast(str, item.after.head),
                carried=carried,
                at=now,
            )
    written = failures.each(records)
    return [item for item in decisions if (item.key or name) in written or (item.key or name) not in records]


def _closed_now(item: Decision) -> tuple[str | None, str | None] | None:
    """The older heads the reviews of the head were carried over from when this decision closed it: by a new job
    `closing`, or, while the hub leads and the records decide, by the step `done` without one (`Decision.carried`);
    else None."""
    order, was = item.after.order, item.before.order
    if order is not None and order.kind == machine.CLOSING:
        return order.carried if was is None or was.id != order.id else None
    closed = item.before.closed_head and item.before.head == item.after.head
    return item.carried if item.after.closed_head and not closed else None


_ENTERED = (
    "SELECT s.state, (SELECT max(t.received_at) FROM hub.session_transition t WHERE t.session_id = s.id"
    " AND t.state = 'working') FROM hub.session s WHERE s.id = %s"
)
"""The session's state (its row, by its key) and when the hub received its newest `working` transition, read through
the partial index `session_transition_working` `(session_id, received_at) WHERE state = 'working'` (`_running`)."""


_TURN = (
    "SELECT s.state, t.received_at, t.reason, t.at FROM hub.session s"
    " LEFT JOIN LATERAL (SELECT w.received_at, w.reason, w.at"
    " FROM hub.session_transition w WHERE w.session_id = s.id AND w.state = 'working'"
    " ORDER BY w.received_at DESC LIMIT 1) t ON true WHERE s.id = %s"
)
"""The session's state, and of its newest `working` transition when the hub received it, its reason and the device's own
time of it, read as `_ENTERED`."""
_TRANSITIONS = (
    "SELECT state, received_at, reason FROM hub.session_transition WHERE session_id = %s ORDER BY seq DESC LIMIT 20"
)
"""The session's newest transitions, the newest first, by the primary key (`_into_turn`): more than two turns have."""


def _into_turn(moves: Sequence[tuple[Any, ...]], at: datetime) -> bool:
    """Whether a job ordered at `at` and handed as soon as it was listed went into a turn that is over by its report:
    the session ended that turn for the prompt, and its transitions reached the hub before the delivery did (a refused
    report is sent again later). `moves` are the rows of `_TRANSITIONS`. The newest turn is the job's own when a prompt
    of the platform began it after `at`; the turn before it, else the newest one, then ended only after `at`."""
    from agent_hub.sessions.prompts import PLATFORM_TURN  # noqa: PLC0415 - as `delivered`

    newest = next((index for index, move in enumerate(moves) if move[0] == WORKING), None)
    if newest is None:
        return False
    ended: datetime | None = None
    if moves[newest][2] == PLATFORM_TURN and in_ms(moves[newest][1]) > at:
        ended, moves = moves[newest][1], moves[newest + 1 :]
    for state, received, _reason in moves:
        if state == WORKING:
            return ended is not None and in_ms(ended) > at
        ended = received
    return False


def _delivered(state: machine.State) -> bool:
    """The state's job was reported delivered (`step`: only such a job of a closed pull request holds)."""
    return state.order is not None and state.order.delivered_at is not None


def _keeps(before: machine.State, after: machine.State) -> bool:
    """The decision keeps the state's job: the same job (`Order.id`), its fields perhaps changed (a label the hub
    writes, `overdue`); not a dropped job (`order` None) or a new one (`_one_job`)."""
    return before.order is not None and after.order is not None and after.order.id == before.order.id


def _running(connection: Connection, state: machine.State, *, now: datetime) -> bool:
    """The state holds a job whose turn may still run (`_one_job`): a job the device has not reported delivered (nor its
    result counted as delivered), or one delivered to a session within `DELIVERY_BOUND` before `now` while the hub has
    received no `working` transition of that session after the delivery - the turn of the delivered prompt has not
    begun. The device reports the delivery as soon as the guest registered the prompt, and the session's transitions
    reach the hub later through the outbox: a session that still reads `idle` holds, and so does a `suspended` one the
    device resumed for the prompt, whose `resuming` and `idle` come before its `working` (Reviews 1 of #2055). The hold
    ends at the latest after `DELIVERY_BOUND`, also when no `working` comes (a report the hub wrote after the turn's
    transitions, a prompt that started no turn); a session that ended (`stopped`, `failed`: ADR-1517's
    `openpulls.store.ENDED`) starts no turn any more, so its job holds nothing. Times compare at the driver state's
    milliseconds (`in_ms`)."""
    from agent_hub.openpulls import store as openpulls  # noqa: PLC0415 - as `newest_main`

    order = state.order
    if order is None:
        return False
    if order.delivered_at is None:
        return True
    if order.session_id is None or order.delivered_at <= now - DELIVERY_BOUND:
        return False
    # the session of a delivered job is a row of the hub, which deletes none (E-66)
    session, began = cast(tuple[str, Any], connection.execute(_ENTERED, (order.session_id,)).fetchone())
    if session in openpulls.ENDED:
        return False
    return began is None or order.delivered_at >= in_ms(cast(datetime, began))


def _turns(running: Callable[[machine.State], bool], item: Decision) -> tuple[bool, bool]:
    """Whether the job the pull request held before the decision may still run, and the one it holds after it
    (`_running`): the same delivered job is read once."""
    before = running(item.before)
    same = _keeps(item.before, item.after) and _delivered(item.before) == _delivered(item.after)
    return before, before if same else running(item.after)


@dataclass(frozen=True)
class _HeavyTurn:
    """The queue for the heavy runs in a pass at `now` of a hub that leads (`heavyqueue`): `taken`, a pull request no
    decision of the pass names may have the turn (`_turn_taken`)."""

    now: datetime
    taken: bool


def _one_job(
    decisions: list[Decision],
    kept: set[str],
    running: Callable[[machine.State], bool],
    busy: set[str | None],
    *,
    name: str,
    failures: failing.Failures,
    turn: _HeavyTurn | None,
) -> list[Decision]:
    """At most one job of a pull request whose turn may still run at a time; the jobs of the task's other pull requests
    are given beside it, in the same pass (ADR-3486; before it the bound was one job of the task) - but those for the
    rows of the heavy runs, which take turns while the hub leads (`turn`; `heavyqueue.turns`).
    One rule keeps a delivered job whose turn may still run (`_delivered` and `running`): a decision that does not keep
    that job (`_keeps`) is not taken, its state stays as it was, whatever `machine.decide` did with the job - dropped by
    `closed` (closed or merged), by a new head or by facts it cannot read (the start), or replaced by a new job of its
    own pull request (a result, an invalid record, a red light check, a write given back, a wait that ran out). A kept
    pull request that is no longer open (closed, merged, or its link gone) is under the same rule (`busy`, decided by
    `step` before `_closed`). So a closing job delivered just before the merge is not cut short, and a session never has
    two jobs of one pull request.
    One job waits for the others: a `hand_back`, whose session runs the whole process of its pull request itself, comes
    only while no other pull request of the task holds an undelivered job or one whose turn has not begun (`held`), so
    it never takes the turn in which the machine's jobs are handed over. A job the facts hide (`Decision.hidden`) is
    handed over in no turn now, so it holds no `hand_back`. Its state stays as it was (`_behind`), a new place stays
    unkept, and the next pass decides it again; it holds no job of the machine.
    The turns of the delivered jobs are read for each pull request by itself (`failures`, `name` the key of the task's
    newest): one whose turn cannot be read keeps its state and holds, its decision is not taken, and it keeps the turn
    for its heavy runs (`heavyqueue.keeps`)."""
    reads = {
        item.key or name: partial(_turns, running, item)
        for item in decisions
        if _delivered(item.before) or _delivered(item.after)
    }
    turns = failures.each(reads)
    unread = [item for item in decisions if (item.key or name) in reads and (item.key or name) not in turns]
    lost = {item.key for item in unread}
    decisions = [item for item in decisions if item.key not in lost]
    # without a delivered job nothing is read (`_running`)
    ran = [turns.get(item.key or name) or _turns(running, item) for item in decisions]
    held = {item.key for item, (run, _) in zip(decisions, ran, strict=True) if run and not item.hidden} | busy | lost
    # a decision that drops or replaces a delivered job whose turn may still run - whatever `machine.decide` decided
    # (`_keeps`): it waits, the state stays as it was and holds (Reviews 1 of #2055 at 7dd5b13, 4d57f92)
    stays = [
        run and _delivered(item.before) and not _keeps(item.before, item.after)
        for item, (run, _) in zip(decisions, ran, strict=True)
    ]
    decisions = [
        replace(item, after=item.before) if stay else item for item, stay in zip(decisions, stays, strict=True)
    ]
    if turn is not None:
        taken = turn.taken or any(heavyqueue.keeps(item.before, turn.now) for item in unread)
        asked, decisions = decisions, _in_turn(decisions, turn.now, taken=taken)
        # a job the queue gives or takes back was never delivered, so nothing is read for it (`_running`)
        ran = [
            (run, runs if item.after is was.after else running(item.after))
            for was, item, (run, runs) in zip(asked, decisions, ran, strict=True)
        ]
    found: list[Decision] = []
    for item, stay, (_, runs) in zip(decisions, stays, ran, strict=True):
        if stay:
            found.append(item)
            continue
        order = item.after.order
        back = order is not None and order.kind == machine.HAND_BACK and _new(item.before.order, order)
        if back and held - {item.key}:
            if item.key is None or item.key in kept:
                found.append(replace(item, after=_behind(item)))
            continue
        if runs and not item.hidden:
            held.add(item.key)
        else:
            held.discard(item.key)
        found.append(item)
    return found


def _in_turn(decisions: list[Decision], now: datetime, *, taken: bool) -> list[Decision]:
    """The decisions with one job for the rows of the heavy runs at a time (`heavyqueue.turns`, with `taken`); one that
    waits for its turn holds no job, so stale facts hide none of it. A given up state keeps its age in the queue
    (`Decision.start`)."""
    entries = [(item.start or item.before, item.after, item.distance) for item in decisions]
    states = heavyqueue.turns(entries, now, taken=taken)
    return [
        item if state is item.after else replace(item, after=state, hidden=item.hidden and state.waiting)
        for item, state in zip(decisions, states, strict=True)
    ]


def _behind(item: Decision) -> machine.State:
    """The state of a pull request whose new job waits for another one's (`_one_job`): as it was, with the reason
    `other_job` while the hub leads; a kept hand-back names its own reason already."""
    order = item.after.order
    if order is None or not order.leads or item.before.waiting or order.kind == machine.HAND_BACK:
        return item.before  # a job of its own that still waits for its delivery is the reason itself
    own = replace(item.before, wait_reason=machine.OTHER_JOB, wait_code=None, wait_read=(), wait_until=None)
    return replace(own, silent_since=None)


@dataclass(frozen=True)
class Decision:
    """One pull request's decision of a pass (`step`): its key in `others` (None: the task's newest), the extra of its
    audit rows (its `number`), its state before and after, for a place kept for a hand-back of this pass the key of
    that hand-back (`hand_backs`, `_followed`), whether the pass started a session for its job (`_one_wake`),
    whether the facts hide its job from the device (`machine.hidden`), whether the state before is another task's
    (`_taken_from`), the time a state kept for another task keeps (`_closed`, `_kept_as`), how far it is from its merge
    (`machine.distance`), whether its kept state could not be read and is given up (`machine.rebuilt`): its state
    before is then the empty one, `start` the one it was decided from, whose age the queue of the heavy runs reads
    (`_in_turn`); and what a closing record of its head without a job names (`machine.closed_carried`). The new state
    of one taken over or given up is always written."""

    key: str | None
    extra: dict[str, int]
    before: machine.State
    after: machine.State
    follows: str | None = None
    started: bool = False
    hidden: bool = False
    taken: bool = False
    at: str | None = None
    distance: int = 0
    anew: bool = False
    start: machine.State | None = None
    carried: tuple[str | None, str | None] | None = None


def _decision(
    key: str | None,
    extra: dict[str, int],
    was: machine.State | None,
    after: machine.State,
    *,
    start: machine.State,
    found: machine.Facts | None,
) -> Decision:
    """The decision `after` with what its facts `found` say of it: without facts it hides and closes nothing. `was` is
    the kept state, None for one that is given up (`Decision.anew`), and `start` the state it was decided from: a head
    closed there already, also in a given up state (`machine.rebuilt`), is not closed again."""
    before, anew = was or machine.State(), was is None
    if found is None:
        return Decision(key, extra, before, after, anew=anew)
    closed = start.closed_head and start.head == after.head
    carried = None if closed else machine.closed_carried(found, after)
    hidden, distance = machine.hidden(found, after), machine.distance(found, after)
    decided = Decision(key, extra, before, after, hidden=hidden, distance=distance, anew=anew, carried=carried)
    return replace(decided, start=start) if anew else decided


def _started(before: machine.State, after: machine.State) -> bool:
    """`wake` started a session for the job, not only noted since when the resting one could take it."""
    return before.order is not None and after.order is not None and after.order.woken != before.order.woken


def _acted(
    connection: Connection,
    task: TaskRow,
    decisions: list[Decision],
    now: datetime,
    wakes: dict[str, Any],
    *,
    leads: bool,
    name: str,
    failures: failing.Failures,
) -> list[Decision]:
    """What the pass does to the sessions of the task: its one wake (`_one_wake`) and, while the hub leads, the end of
    the reviews that gave their verdict (`given`). Those are read before the wake, whose start audits its session, so no
    read of them follows an audit row (ADR-1191 section 3). `wakes`, `name` and `failures` are those of `_one_wake`. The
    end of the reviews belongs to no pull request: a failure of it is counted by itself (`given.KEY`), its rows and
    hints are undone, and every decision stands."""
    effects = cast(Effects | None, wakes["effects"])
    finished: list[UUID] = []
    if leads and effects is not None:
        finished = failures.each({given.KEY: partial(given.finished, connection, task.id, now)}).get(given.KEY, [])
    decisions = _one_wake(connection, task, decisions, now, wakes, name=name, failures=failures)
    if effects is not None and finished:
        hints = Effects()
        if failures.each({given.KEY: partial(given.end, connection, task.id, finished, now, hints)}):
            effects.extend(hints)
    return decisions


def _one_wake(
    connection: Connection,
    task: TaskRow,
    decisions: list[Decision],
    now: datetime,
    wakes: dict[str, Any],
    *,
    name: str,
    failures: failing.Failures,
) -> list[Decision]:
    """The wake of the pass (`wake`), after every read: the decisions in their order until one starts a session; the
    rest get no wake of their own, since a started session is no `gone` one and it would start nothing. A started
    session gets every job of the task, so each of them keeps the start (`_shared`), and its end counts for all, also
    once the pull request it was started for is closed: the next start waits the longest
    `machine.start_wait` of the jobs no session took, whichever job it is for; a job ordered after that end waits only
    its own (`wake`), so a new conflict never waits for the failed starts of another job. A job the facts hide
    (`Decision.hidden`) wakes nothing: no session could take it now. Its time goes on, and so does the time a resting
    session has to take it (`Order.able_since`), unless the job was hidden for longer than `DELIVERY_BOUND` after the
    newest contact it keeps (`untaken._watched`). `wakes` holds `step`'s
    `online_seconds` and `effects`, passed for every task; a start needs both (`_woken`). A wake that fails is counted
    under its pull request (`failures`, `name` the key of the task's newest), whose decision stands. It is the only one
    of the pass, because the start of any other job of the task would mostly fail for the same reason; the next pass
    tries again, the job whose start failed least often first and of several the one tried longest ago
    (`failing.Failures.turn`), so one that always fails keeps no other waiting."""
    found = list(decisions)
    session: UUID | None = None
    orders = [item.after.order for item in decisions if item.after.waiting]
    waits = [machine.start_wait(order) for order in orders if order is not None]
    wakes = {**wakes, "wait": max(waits, default=timedelta())}
    failed, several = False, sum(item.after.waiting and not item.hidden for item in decisions) > 1
    for index in sorted(range(len(decisions)), key=lambda at: failures.turn(decisions[at].key or name)):
        item = decisions[index]
        key = item.key or name
        if failed and item.after.waiting:
            failures.keep(key)  # not tried in this pass: what failed for it before stays counted
        if failed or session is not None or item.hidden:
            continue
        woken = _woken(connection, task, item.after, now, wakes, key=key, failures=failures)
        failed = key in failures.found
        if failed and several:
            failures.tried(key)
        started = _started(item.after, woken)
        if started:
            session = cast(machine.Order, woken.order).woken
        if woken is not item.after:
            found[index] = replace(item, after=woken, started=started)
    return found if session is None else [_shared(item, session) for item in found]


def _shared(item: Decision, session: UUID) -> Decision:
    """The decision with the `session` the pass started kept on its undelivered job too, which that session gets as
    well; the audit names the start once, with the job it was made for (`Decision.started`)."""
    if item.started or not item.after.waiting:
        return item
    order = _started_for(cast(machine.Order, item.after.order), session)
    return replace(item, after=replace(item.after, order=order))


def _started_for(order: machine.Order, session: UUID) -> machine.Order:
    """The undelivered job with the main session the hub started for it (`Order.woken`, `Order.starts`)."""
    starts = order.starts + (order.woken is not None)
    return replace(order, woken=session, starts=starts, able_since=None, able_seen=None, held=None)


_ONE = _PULLS.format(open=" AND r.full_name = %s AND p.number = %s")
"""One pull request of the task the hub keeps, by its repository and number (`_closed`)."""
_STATES = (
    "SELECT r.full_name, p.number, p.state FROM unnest(%(repos)s::text[], %(numbers)s::int[]) AS k(repo, number)"
    " JOIN hub.core_repo r ON r.full_name = k.repo"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = k.number"
    " JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id AND ct.number = p.number"
    f" WHERE ct.task_id = %(task)s AND {_TASK_LINK}{UNHANDED}{SOLE} ORDER BY p.read_at"
)
"""The state of those of the named pull requests that are the task's (the conditions of `_ONE`)."""
CLOSED_KEPT = timedelta(days=7)
"""How long the whole state of a closed pull request of the task stays kept, then its marker alone (`_marker`); the
history of the mode's row keeps the rest (E-66)."""


def _long_closed(state: machine.State, now: datetime) -> bool:
    """The kept pull request was decided `closed` at least `CLOSED_KEPT` ago."""
    return state.step == machine.CLOSED and state.since is not None and state.since <= now - CLOSED_KEPT


def _marker(state: machine.State) -> machine.State:
    """What stays of a pull request long closed: that the driver decided it `closed`, and what the machine takes over
    when it starts over (`machine._observed`). So one reopened later is decided as any other reopened one, never as
    one seen for the first time (`first_seen`), which could end it without its closing job."""
    return machine.State(
        step=state.step, repo=state.repo, number=state.number, head=state.head, since=state.since, taken=state.taken
    )


def _states_of(connection: Connection, task_id: UUID, keys: Collection[str]) -> dict[str, str]:
    """The state of each of the pull requests `keys` (`key_of`) the hub still keeps as the task's, in one statement."""
    if not keys:
        return {}
    names = [pull_of(key) for key in sorted(keys)]
    of = {"task": task_id, "repos": [name[0] for name in names], "numbers": [name[1] for name in names]}
    rows = connection.execute(_STATES, of).fetchall()
    return {key_of(str(repo), int(number)): str(state) for repo, number, state in rows}


_READIED = (
    "SELECT r.full_name, p.number FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE ct.task_id = %s AND (ct.role = 'created' OR ct.source = 'title') AND p.state = 'open' AND EXISTS (SELECT 1"
    " FROM hub.core_pull_intent i WHERE i.repo_id = p.repo_id AND i.number = p.number AND i.head_sha = p.head_sha"
    " AND i.kind = 'ready' AND i.mode = 'hub' AND i.recorded_at > %s)"
)


def readied(connection: Connection, task_id: UUID, since: datetime) -> frozenset[str]:
    """The open pull requests of the task (`key_of`) of whose head the hub recorded its own Ready after `since`: a step
    right now would order the same from the session a second time (`step`, `left_alone`), so the sweep decides them once
    it is written or failed."""
    rows = connection.execute(_READIED, (task_id, since)).fetchall()
    return frozenset(key_of(str(repo), int(number)) for repo, number in rows)


def _closed(
    key: str,
    was: machine.State | None,
    value: dict[str, Any],
    state: str | None,
    *,
    connection: Connection,
    task_id: UUID,
    switches: Switches | None,
    now: datetime,
    newest: str | None,
    once: Once,
    leads: bool = False,
) -> Decision | None:
    """The decision of a kept pull request `key` (`key_of`) that is no pull request of the pass's others (`step`), by
    the `state` the hub keeps of it (`_states_of`): merged or closed, it is decided once with its own facts - the
    machine's `closed`, its rows naming its number, once no job of it may still run (`step` keeps it as it was
    meanwhile) - and its state stays kept for `CLOSED_KEPT`, so its carried runs count for its merged head
    (`carry.covered`); a kept `closed` one is not read again. One the hub no longer keeps as the task's (its link or its
    repository gone) is no pull request of the task any more, and an open one that is the task's `newest` has its state
    of its own: both drop without a decision (None). Any other open one was reopened after the step read the open ones,
    before `state` was read or after it: it keeps its earlier state, and the next pass decides it as every open one, so
    it gets no closing job here, which `_closing_records` would not see. One another task drives now (`state` None too)
    stays kept as it is stored (`value`), without a job a session could still get (`machine.handed_over`), until that
    task took it over (`_awaited`). `was` is None for a kept state `value` that cannot be read and is given up
    (`failing`): it becomes `closed` from what `machine.rebuilt` takes over, while one another task is still to take
    over fails on, which keeps it as it is stored."""
    repo, _, number = key.rpartition("#")
    if state is None and value.get("step") != machine.CLOSED and _awaited(connection, task_id, value):
        own = machine.State.of(value) if was is None else was
        return Decision(key, {"number": int(number)}, own, machine.handed_over(own, now), at=_kept_at(value))
    if state is None or (state == "open" and key == newest):
        return None
    if state != "open" and was is not None and was.step == machine.CLOSED:
        return Decision(key, {"number": int(number)}, was, was)
    pull = connection.execute(_ONE, (task_id, repo, int(number))).fetchone()
    if pull is None:
        return None
    found = _facts_of(connection, task_id, pull, switches, now, own=False, leads=leads, once=once)[0]
    before = machine.rebuilt(value, found, now) if was is None else was
    after = before if found.open else machine.decide(found, before, now, lambda: UUID(uuid7()))
    return Decision(key, {"number": int(number)}, was or machine.State(), after, anew=was is None)


def first_seen(state: machine.State, found: machine.Facts) -> machine.State | None:
    """The first decision of an older open pull request the driver sees for the first time - at the rollout of the
    addendum "Every open pull request", or when a link to it comes later -, never one that moved to `others` from the
    task's newest. Only a first decision that judges the head counts (`found.turn_ended`); while the session's turn runs
    nothing is kept (None), and the next pass sees the pull request first again. While the hub leads, a head without a
    Review 1 is judged during the turn too (`machine._finished_in_turn`), so its job and the start of its wait
    are kept, and so is a job that waits for no turn (`machine._urgent`). A first decision that finds both reviews of
    the head clean and its checks green (a closing job) may follow a closing step that ran before, by the hub or by hand
    (DFXswiss/agent#1899, comment
    7921718825): it becomes `done` with `State.closed_head`, no closing job for that head. Every other first decision is
    kept as decided: a review or a check still missing means the closing step cannot have run for the head, so its
    closing job comes as always - unless its new job is a hand-back that would wait behind another one of the task, then
    it is not kept (`_one_job`)."""
    order = state.order
    if not found.turn_ended and not (found.leads and (found.review1 is None or order is not None)):
        return None
    if order is not None and order.kind == machine.CLOSING:
        return replace(state, step=machine.DONE, order=None, closed_head=True)
    return state


def _woken(
    connection: Connection,
    task: TaskRow,
    state: machine.State,
    now: datetime,
    wakes: dict[str, Any],
    *,
    key: str,
    failures: failing.Failures,
) -> machine.State:
    """`wake` of a decided state when `step` was called with both values a start needs (`wakes`: its `online_seconds`
    and `effects`, passed for every task, with facts or without, and the `wait` of `_one_wake`; the sweep gives both, a
    call without them starts nothing); at most one start in a pass (`_one_wake`). The hints of a start that failed go
    out no more than its rows (`failures`, `key`)."""
    if not state.waiting or wakes["online_seconds"] is None or wakes["effects"] is None:
        return state
    effects = Effects()
    done = failures.each({key: partial(wake, connection, task, state, now, **{**wakes, "effects": effects})})
    if key not in done:
        return state
    wakes["effects"].extend(effects)
    return done[key]


def _rows(
    before: machine.State, after: machine.State, *, extra: dict[str, int], started: bool, cause: str = SESSION_ENDED
) -> tuple[list[dict[str, Any]], bool]:
    """The details of the audit rows of one pull request's decision, in their order (`extra`: the number of a pull
    request besides the task's newest, the addendum "Every open pull request"; `started`: the pass started a session
    for its job, `Decision.started`, because of `cause`), which `step` writes last; and whether
    its device is to be told: of a new job, one that waits for the session's turn no longer, one overdue, one told
    again, and one the device can get only from this pass on, since the facts hid it before or its runs that are red no
    more are out of it now (both as `told` without a row). Never of one the facts hide: the device would find nothing,
    and the pass that shows it tells of it."""
    rows: list[dict[str, Any]] = []
    if after == before:
        return rows, False
    old, order = before.order, after.order
    # the job became overdue: it stays undelivered after the decision (a result that counted as its delivery is none)
    same = old is not None and order is not None and order.id == old.id
    overdue = same and cast(machine.Order, order).overdue and not cast(machine.Order, old).overdue
    again = same and cast(machine.Order, order).told > cast(machine.Order, old).told
    if overdue:
        rows.append(
            {"mode": MODE, "step": before.step, **_job(cast(machine.Order, old)), "reason": UNDELIVERED, **extra}
        )
    # audited once per new reason or code: a moving time or count of the same failed read is kept, never audited again
    # the reason of `start`, else the reason of a silent wait in another step (item 6b): never both at once
    named = (after.start_reason, after.start_code, after.start_read)
    if after.start_reason is None:
        named = (after.wait_reason, after.wait_code, after.wait_read)
    earlier = (before.start_reason, before.start_code) if after.start_reason is not None else None
    if earlier is None:
        earlier = (before.wait_reason, before.wait_code)
    new_step = after.step != before.step
    new_job = _new(old, order)
    # the row of a step or a job never carries a reason; a reason is a row of its own after it, so the measurement
    # counts every entry into a step as that step (`scripts/measure_pr_process.py` `audit_steps`)
    if new_step or new_job:
        job = _job(cast(machine.Order, order)) if new_job else {}
        rows.append({"mode": MODE, "step": after.step, **job, **extra})
    for waits, waited in zip(_job_waits(order), _job_waits(old if same else None), strict=True):
        if waits is not None and waits != waited:
            job = _job(cast(machine.Order, order))
            rows.append({"mode": MODE, "step": after.step, **job, "reason": waits, **extra})
    if named[0] is not None and (named[:2] != earlier or new_step):
        reason: dict[str, str | int] = {"mode": MODE, "step": after.step, "reason": named[0]}
        if named[1] is not None:  # a code of a closed list of the database, as auto-merge's `read_code`
            reason["read_code"] = named[1]
        reason.update(named[2])
        rows.append({**reason, **extra})
    if _became_late(before, after):  # an error of its own, beside the reason of the wait
        rows.append(
            {"mode": MODE, "step": after.step, "reason": _LATE.get(cast(str, after.late), REVIEW_LATE), **extra}
        )
    if after.repeats is not None and (before.repeats != after.repeats or after.repeated > before.repeated):
        # what repeats without an end, a row of its own with each further time (ADR-4718)
        rows.append({"mode": MODE, "step": after.step, "reason": after.repeats, "count": after.repeated, **extra})
    if started:
        rows.append({"mode": MODE, "step": after.step, **_job(cast(machine.Order, order)), "reason": cause, **extra})
    offered = same and cast(machine.Order, old).parked and not cast(machine.Order, order).parked
    narrowed = same and cast(machine.Order, old).runs != cast(machine.Order, order).runs  # `machine.stands`
    shown = after.waiting and (narrowed or (same and before.hidden_since is not None))
    return rows, after.hidden_since is None and (new_job or overdue or again or offered or shown)


def _job_waits(order: machine.Order | None) -> tuple[str | None, str | None]:
    """Why a job no session got yet waits (`machine.JOB_REASONS`): for the end of the session's turn, and for what keeps
    the session that does not take it from being replaced; each is audited once when it begins."""
    if order is None or order.delivered_at is not None:
        return None, None
    return machine.PARKED if order.parked else None, order.held


def delivered(
    connection: Connection,
    task_id: UUID,
    order_ids: Collection[UUID],
    session_id: UUID,
    now: datetime,
    *,
    device: UUID,
) -> bool:
    """The jobs `order_ids` of the task reached the session in one prompt: the `delivered_at` of each is set once, in
    one write, and audited by the device (`task.mode_driver` with the step of its pull request, and its `number` for a
    pull request besides the task's newest); whether one changed (False: the mode is off, none is a job of the task's
    newest or of another open pull request of it any more - the addendum "Every open pull request" -, or all were
    delivered before). `Order.mid`, and `mid` in the audit row, keep whether the prompt went into a turn with its own
    work: one that ran before the job was ordered, or one a person began, also when that turn is over by the report
    (`_into_turn`; never for a job that waited for its end, `Order.waited`). Else the job began the turn
    (`machine.State.taken`), and `begun` in the audit row says that the hub knew that turn before the report: no turn of
    the job is still to come (`agent_hub.earlystop.store.handed_job`). It says so as well when that turn was another one
    the platform began after the order, for example a continuation, and the job's own is not known yet: the hub cannot
    tell the two apart."""
    from agent_hub.sessions.prompts import PLATFORM_TURN  # noqa: PLC0415 - only a delivery needs the prompts

    row = connection.execute(ROW.replace(" SKIP LOCKED", ""), (task_id, MODE)).fetchone()
    if row is None:
        return False
    task = TaskRow(*row[1:])
    stored: dict[str, Any] = dict(row[0] or {})
    others_kept: dict[str, Any] = dict(stored.pop(OTHERS, None) or {})
    turn = connection.execute(_TURN, (session_id,)).fetchone()
    since = None if turn is None or turn[0] != WORKING else turn[1]
    details: list[dict[str, str | int]] = []
    moves: list[tuple[Any, ...]] | None = None

    def over(order: machine.Order) -> bool:
        """The job went into a turn that is over by now (`_into_turn`); the transitions are read once."""
        nonlocal moves
        if not order.leads or order.waited:
            return False  # only a hub that leads hands a job into a turn, and never one that waits for its end
        if moves is None:
            moves = connection.execute(_TRANSITIONS, (session_id,)).fetchall()
        return _into_turn(moves, order.at)

    def handed(value: dict[str, Any]) -> dict[str, Any] | None:
        """The state `value` with its job delivered; None when it holds none of `order_ids` that waits, or cannot be
        read (`failing`)."""
        kept = failing.readable(value)
        order = None if kept is None else kept.order
        if order is None or order.id not in order_ids or order.delivered_at is not None:
            return None
        # a turn a person began is on that instruction, also when the job was ordered before it
        before = since is not None and (in_ms(since) <= order.at or cast(Any, turn)[2] != PLATFORM_TURN)
        mid = before or over(order)
        # the turn of the job may have begun, and even ended, before its report: then it counts from its beginning, by
        # the device's clock as the rest it is compared with (`Facts.rested`): the hub may receive both late, together
        opened = None if turn is None or turn[1] is None or in_ms(turn[1]) <= order.at else turn
        began = now if opened is None else min(now, opened[3])
        begun = not mid and opened is not None and opened[2] == PLATFORM_TURN
        turned: dict[str, str | int] = {"mid": True} if mid else {"begun": True} if begun else {}
        details.append({"step": str(value["step"]), **turned})
        taken = {} if mid else {"taken": [str(session_id), format_time(in_ms(began))]}
        job = replace(order, delivered_at=in_ms(now), session_id=session_id, mid=mid, held=None)
        return {**value, **taken, "order": job.json()}

    own = handed(stored)
    if own is not None:
        stored = own
    for key, value in others_kept.items():  # the jobs of the task's other open pull requests
        other = handed(value)
        if other is not None:
            others_kept[key] = other
            number = other.get("number")  # a hand-back of a pull request the hub cannot name names none
            details[-1] |= {} if number is None else {"number": int(number)}
    if not details:
        return False
    state = {**stored, OTHERS: others_kept} if others_kept else stored
    modes.keep_hub_driver(connection, task, MODE, state, now=now, delivered=(device, details))
    return True
