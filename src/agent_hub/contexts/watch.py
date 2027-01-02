"""The central watch of merge conflicts of linked pull requests (ADR-608; 03-api.md section 6.1).

Every session that works on a pull request in conflict learns of it, without a person and decided centrally (ADR-608,
2026-12-04). Before, only the branch keeper of the device that opened a pull request watched it (`agent_runner.github.
keeper`, ADR-352), and only while that device still held a live main session of the task: a pull request another task
or a person opened, a task whose session moved to another device and a task whose session failed were never told.

The hub cannot read the index (`hub.pr_link` holds opaque tags, 04-crypto.md section 4.11a), so it does not read GitHub
itself. It decides centrally **who** watches what and keeps the result:

- **Assignment** (`assigned`, `GET /v1/device/pr-watch`): every link of an open task - whatever made it: the task's own
  `github.create_pull_request`, another task's, a person's `pr link` - with a sealed body and no final outcome, and
  every link with a sealed body whose auto-merge outcome is pending ("Auto-merge"), in a workgroup the device serves, is
  watched by the device of the task's **newest main session**, in whatever state that
  session is (working, idle, suspended, failed, stopped). That device holds the session's records, the person it acts
  for and the workgroup key, so it can open the link and read the pull request with the identity the task's operations
  use. When the task moves to another device (a new session, a failover), the watch moves with it at the next read.
  The answer also carries the notices that wait for the task (`notices`): those of tasks whose newest main session is
  on the device and live (not `failed`, `stopped` or `stopping`).
- **Report** (`report`, `POST /v1/device/pr-watch`): the watching device sends the state it read per link - `clean`,
  `conflict` with its opaque `conflict_key`, `checking` (GitHub has not computed it, or the device could not read the
  link this round), `merged` or `closed` - and, when it told a session of the conflict, that session
  (`told_session_id`). An item of a link the device does not watch (unknown link, another device's task, a closed task
  or a session that is no longer the newest) answers `found: false` and changes nothing. The hub keeps the state in
  `hub.pr_link_watch` (`checked_at`, `conflict_since`, `told_*`), which `GET /v1/workgroups/{wg}/pr-links`, the single
  link read and the `link` of the involvement answer (ADR-650, `pr show`) show as `watch`; `checked_at` is the time of
  the newest report that read the pull request (for a link whose first report was `checking`, the time of that report:
  the row exists from the first report on) or of the hub's own write of a closed task's link ("Closed tasks"),
  whichever came last; `polled_at` (internal) the time of the newest report at all or of that write, whichever came
  last, which orders the assignment. A stored `checked_at` never moves back: a writer takes its time before it holds
  the row's lock, so of two writers the one that locks later may carry the older time, and each statement that writes
  the column keeps the later of the stored time and its own (`GREATEST`, decided under the row's lock: `_UPSERT_MANY`,
  `_READER_ENDED`, `linkstates._settle_sql`, `agent_hub.pulls.linked._settle_sql`). The frame `pr_watch` carries the
  stored time, and a page orders the frames of a link by it ("Live"), so the frame of the write that committed later
  is never the older one.
- **A conflict without a live session** (an item with `notice`, the sealed notice text): the hub keeps the notice for
  the task (`hub.pr_link_notice`, one per link, a newer conflict replaces it) and starts a new main session of an open
  task whose newest main session ended `failed` or `stopped` - not one a person stopped (audit `session.control`
  `stop`), not a failure a person must change (only where HOT-51 itself would start an attempt, `_may_restart`, and
  not once it gave up on the task), not a session this watch started itself (at most one start in a row, no loop),
  and never a closed task. The session's first transition
  `requested` carries the reason `WAKE_REASON` and no `triggered_by` (the hub chooses nobody it acts for); like
  HOT-51's attempt it takes over the prompts its predecessor did not deliver - each turn acts for its prompt's author,
  the notice for the person sealed into it - and HOT-51's count of attempts goes on across it
  (`prompts.RETRY_REASONS`: the watch and HOT-51 never restart a task in turn without end); the report takes the prompt
  lock of such a task before any other lock, then a key share of the reported links' rows, then the audit lock, before
  any other row, and never waits for a task row (`_lock`, `_task_free`), so a person's follow-up written at the same
  moment is received after the new session, and starts sessions only for the tasks it locked so (a session that ended
  later, or a task row another writer holds, waits for the next report); it locks at most `STARTS_PER_REPORT` tasks,
  the first in the order of the items among those the conditions above admit (with an untold conflict and a task row
  no other writer holds, as `_conflict` asks), decided before its locks and again under them (`_startable`,
  `_conflict`, `_wake`), so a refused task never takes the place of a later one (ADR-2431);
  the report creates the session waiting and
  the scheduler's worker places it right after the answer (ADR-2431, `_start` with `later`); the device it is placed on
  delivers the notice as a prompt of the platform (`notices`), which names the person the turn acts for inside its
  sealed body. A notice that cannot be delivered now - a person stopped
  the session, no device is free - waits and goes to the next main session of the task. The answer per item says what
  happened (`wake`): `started` (a session was started for it), `live` (the newest main session lives and takes it),
  `waits` (it waits for the next session; when another writer holds the task row, nothing is kept and the device
  reports the conflict again with its next tick) or `told` (this conflict was told already, nothing kept).
- **Live** (PR-LIST-OPEN): a report that changes what a reader is shown of a link - its first report, another state,
  another conflict, or a state the hub no longer called current read again (`_shown_anew`), or another `untold` (a
  session told, another reason) - sends the frame `pr_watch` `{wg_id, epoch, tag, watch, untold}` after the commit
  (`_send`; the job `contexts.pr_watch_untold` sends it for each link it audits), only to the readers of the
  link's workgroup, so an open
  "Pull requests" view updates the row as the device's read arrives; a `checking` of a stored state, a report that
  only confirms a current state and `untold`, and the report of a closed task's link (it changes no stored state)
  send nothing. The job `contexts.pr_watch_outcomes` sends the frame too, after its commit and with `untold` null, for
  each closed task's link whose watch row it wrote from the hub's reader (`reader_frames`, "Closed tasks").
- **Closed tasks** are never reopened by the watch: their links are not assigned and a report of one is `found:
  false` - except a link whose auto-merge outcome is pending (below), which stays assigned until the device reported
  that outcome; its report only decides auto-merge and renews the link's `polled_at` (so it moves to the end of the
  assignment like every reported link): it stores no merge state, keeps no notice, starts no session and audits no
  `pr.conflict`, so a conflict first reported then counts as new once the task is reopened (`detected`).
  The conflict stays visible where the last report of the open task left it (`watch` of the link) - until
  `reader_ended` (below) stores the reader's state over it - and in `pr list`/`pr show`, which read a stored state
  the hub no longer calls current (older than `CURRENT_S`, `watches`) fresh through a device; a person who writes into
  the task reopens it as always, and its next session is told.
  The hub itself writes the watch row of a closed task's link from its reader's state (`reader_ended`, the job
  `contexts.pr_watch_outcomes`; amendment of 2026-12-22: such a link stayed open for ever on the "Pull requests" page
  and in every figure); no device is asked and nothing is read at GitHub (KONZEPT E-88, E-93). It takes a link
  without an outcome whose watch row names a pull request (`repo_id`, `number`, kept from a device's report that named
  it, "The state from the hub's reader") that `hub.core_pull_task` ties to the link's own task, in a repository that
  is listed, coordinated and read without an error by a reader that is `ok` (the repository conditions of
  `_PULL_STATE`), and whose stored state is not `merged` and differs from the reader's: it stores the reader's
  `merged` or `closed`, or `checking` when the stored state is `closed` and the reader keeps the pull request open
  again (reopened), and clears the conflict columns and the reason. Where the hub's records tie the links marked as one
  with it to different pull requests it stores no end, and `checking` only by the tie of the link's own watch row.
  A stored `merged` is final. Any other link of a
  closed task keeps its last state and stays open: its state is not read, so it is never dropped as finished.
- **Once per conflict**: a conflict is the pull request on one head until a report reads it `clean`. The device's
  `conflict_key` names the link and the head, never the tip of the base branch, so a push to the base branch is no new
  conflict; a report that reads `clean` forgets what was told (`_FORGET`), so a conflict that comes back on the same
  head is told again. A runner before this rule still names the base tip in its key and is served as before.
  A notice is kept only for a `conflict_key` that was not told for the link (`told_key`); a
  report of a told session ends the link's waiting notice; a report that settles the state otherwise (`clean`, or the
  pull request `merged` or `closed`) drops it, while `checking` (pending data, or a link the device could not read
  this round) changes nothing but `polled_at` - the stored state keeps the time it was read, so the hub stops calling
  it current once it is older than `CURRENT_S` (`watches`) and `pr list` reads it fresh. A kept notice is handed out
  only while the link is in a conflict (also a
  newer one: the device then takes only the person sealed into it), of an open task whose link has no final outcome.
  The device dedupes its own notices the same way (`agent_runner.github.watch`).
  A conflict of a core repository the hub itself gave a prompt of counts as told too (`_guarded`): an order of the guard
  of open pull requests (ADR-1517) or the conflict job of the coordinator mode (ADR-1417) for the present head, made
  since the last clean read (`clean_at`). The item of such a link carries `guarded`, so the device hands no prompt of
  its own, and a report of it is kept as told by the session that got that prompt, with the time of its order. A report
  says what its assignment said, so it may read `clean` after the hub ordered the prompt of a newer conflict. A clean
  read therefore counts from the link's report before it (`_CLEAN_AT`), which is older than that assignment.
  What a session was told of a core pull request counts only for the head it was told of (`told_head`, `TOLD_HEAD`):
  the report names it (`pull.head_sha`, `Item.head`, once the assignment says `pull_heads`), so a report that comes
  after the next push neither holds back the prompts of the new head nor counts as one.
  A pull request the coordinator mode drives (`coordinator.store.driven`) is `guarded` also before that job: the job
  `conflict` is a step the mode always takes, so a notice of the watch before it would be a second prompt.
- **A conflict that stands still** (`_reminders`): while a task rests, its told conflicts are due again `REPEAT_AFTER`,
  the interval of the guard, after the last prompt of the oldest of them (`told_at`), whatever the base does. The item
  of each of them then carries `remind` and the answer `remind_text`, the prompt with one place for the names of the
  pull requests, which only the device can open. The device hands that one prompt for all of the session's
  (`agent_runner.github.watch`, step 4a) and reports each with the time its `remind` named (`reminded`), which starts
  their time anew and counts them. A report that comes twice, or after the conflict was read clean, names a conflict
  or a time that is no longer the kept one: it counts nothing, and nothing else of its item is stored either, since the
  link's state is newer (`_reminders_taken`). The reminders end where the guard's wakes end (`openpulls.wakes.used_up`): per conflict two at one head
  (`reminders`) and six over all heads (`reminders_total`), until a report reads the link clean or a person writes to
  the task. The report that reads the conflict still standing an interval after the last one records the limit, and with
  it in one transaction the attention record of the idle task, which shows it to a person (`_standstills`,
  `reminders_used_up`, `openpulls.wakes.reminded_out`). It shows the same for a reminder that no session took within
  `UNTAKEN_AFTER` although the task rested all that time (a session that cannot be resumed, a pause). The job
  `contexts.pr_watch_untold` is the safety net for a device that reports nothing.
- **One reminder for a task** (`_reminders`, `guard_waits`): a task has one clock for its conflicts, whoever reminds of
  them: the newest reminder one of its sessions took (`reminded_at`) and the newest order of the guard for a conflict.
  No reminder comes before `REPEAT_AFTER` after either, so a conflict a full prompt (`REMIND_NAMED`) did not name waits
  for the next interval. A task whose conflicts are all in core repositories is reminded by the guard
  (`agent_hub.openpulls`, ADR-1517 section 14). Where it also has one outside them, which only the device can name, the
  watch's reminder names the told ones of both kinds, of the core ones those the guard would tell now
  (`_core_standing_sql`): the guard waits for it `GUARD_AFTER` longer than it is due, and counts it as its own notice
  (`openpulls.store.reminded`).
- **Ended pull requests**: the device reports `merged` or `closed` for every link it watches, also for links nobody's
  `pr-outcomes` covers (a person's link). A merged pull request is no longer assigned (unless its auto-merge outcome
  is pending, below); a closed one stays (it may be reopened) and moves to the end of the assignment with every
  report like every other.
- **Outcomes the watch settles** (ADR-608, amendment of 2026-12-12, point 6): a link a device's `github.merge_base` made
  (`HUB_OUTCOME`) has no device that reports its outcome, so its task would wait for its merge without end. The job
  `contexts.pr_watch_outcomes` takes its outcome from the watch's report instead (`agent_hub.tasks.completion.
  settle_watched`): `merged` or `closed` becomes the link's outcome, a later read `clean` or `conflict` of a link it
  booked `closed` makes it open again (such a link stays assigned while its task is open), each audited `pr.outcome`
  with the hub as actor, and the task is booked completed by the rule of `POST /v1/device/pr-outcomes`. The job books
  the watch's `merged` of every other link of a session as well while its device has not reported it (HOT-53,
  2026-12-16), never its `closed`; such a merge waits for that device's review facts (ADR-1153).
- **Auto-merge** (ADR-695 section 10): the assignment item of a link that is a candidate carries `auto_merge` (the
  merge account, the protected paths, the release branches, the extra checks and the attempt the hub ordered); the
  device reports the outcome of an attempt with the item (`Item.auto_merge`), and the hub decides on it and on its
  own facts of the head (ADR-1316 P5, `agent_hub.automerge.hubfacts`) in the same transaction
  (`agent_hub.automerge.store.decide`, after the item's merge state was kept), answering the item's `auto_merge` with
  the link's state and the merge it orders now. The report takes the audit lock before any row of an item with
  `auto_merge` (`_lock`). A link whose outcome is pending (`automerge.OUTCOME_PENDING`: `merging`) stays assigned and
  its report is found whatever changed since the order - its pull request has an outcome, is reported merged, its task
  is closed, a person's setting restarted it, nothing wants it any more, the workgroup switch is off or the merge
  account is no longer valid: a device a hub before WP-29a ordered to merge did so right after the report that ordered
  it, and these may come before its next report. Such an item carries `auto_merge` with `attempt` always null (WP-29a,
  RG-04: the hub orders no device to merge, `automerge.assignment`) and, unless the hub's merge executor holds the
  attempt, `pending_attempt` with the attempt's ID only: the device reports the outcome it stored, or `outdated` for
  an attempt it never began; the hub takes it then (`merged`, audit and metric; `outdated` ends the pending state;
  after a person's setting a refusal or `outdated` starts the link afresh) and orders nothing new for a link that is no
  candidate. A link the device cannot open is reported `checking`, with `auto_merge` carrying only that outcome. Which
  of its attempt rows the device may stop reporting - the hub took the outcome, or no link awaits it any more - the hub
  answers on `POST /v1/device/auto-merge-attempts` (`automerge.settled`).
- **Adopted links** (ADR-608, amendment of 2026-12-12): a link belongs to the task that opened it (ADR-084 section 1),
  so the link of a closed task was nobody's, also while another open task worked on its pull request. Such a link -
  a sealed body, no outcome, no pending auto-merge outcome - is watched for the open task with the newest
  `hub.pr_involvement` row (ADR-650) of its epoch and tag in a working role (`WORKING_ROLES`): its item names that task,
  its newest main session, the row's sealed body and origin (bound to that task, so its device opens it like a link),
  and a report of it is found for that task (`_WATCHER`). A conflict a session of another task was told of is none of
  the watching task's (`_TOLD`).
- **Bound** (ADR-608, amendment of 2026-12-12): every item carries `tell`, the hub's order to tell the conflict by the
  watch itself in every live state of the session - an idle or suspended one too, which an older runner leaves to
  its branch keeper's round, whose failures the hub never sees - once the current conflict key is untold and the
  conflict has been untold for `TELL_AFTER_S` (`conflict_at`: a newer key of a conflict nobody was told of keeps the
  time, `_watch`), or while a notice waits for it (`_tell`). A report says why it did not read the link or did not tell
  its conflict (`Item.reason`, kept as `pr_link_watch.reason`). A link of an open task whose current conflict no session
  of the watching task was told of, or that no report read, for `BOUND_S`, is `untold` `{since, basis, reason}`
  (`untold`, shown with the link; `basis` says what `since` is) with the hub's own reason first - no sealed body, no
  main session, a session on no device or on a device that is not online, a session that ended while the conflict
  waits, the hub's reader that does not keep the repository of the link's covered pull request current (`reader`, with
  its cause as `read`: GitHub's error, the reader's hold and the account's quota, ADR-1316 section 4) - then the
  device's; the job
  `contexts.pr_watch_untold` audits it on the task once per reason (`untold_scan`, then each link in a transaction of
  its own, `untold_link`), also when no device reports at all.
- **Auto-fix** (ADR-1088, feature `auto_fix_conflicts`): the decision is the hub's own on its central pull request state
  (`agent_hub.autofix`). While the switch is on, an item carries `auto_fix {open, fixing}`: whether the link's watching
  task has an order that is open, or taken while its turn runs, and the pull requests (`owner/name#n`) of those orders
  (`autofix.store.fixing`); the device hands no conflict notice of its own only for a link whose pull request it opened
  an open order's `chat {repo, number}` names, and reports that link told by the session that took the order
  (`told_session_id`). A session auto-fix started
  (`prompts.CONFLICT_FIX_REASON`) is never followed by a start of this watch (`_may_restart`), nor is one the guard of
  open pull requests (`prompts.OPEN_PULL_REASON`, ADR-1517) or the repair of a red branch started
  (`prompts.REPAIR_REASON`, ADR-4983).
- **Pull request text** (owner decision of 2026-12-14; CONTRIBUTING.md "Pull request text", ADR-702 as amended): an
  item may carry `text`, the codes of the rules the pull request's title and text break under the binding rule of its
  repository as the watching device judged them (`TEXT_CODES`; empty: they keep it) - also a text changed on GitHub
  outside the platform. The hub keeps them on the link's watch row (`text_codes`, `text_at`; `_text`) and shows them as
  `text {codes, checked_at}` of the link's `watch` (`watches`; absent before the first judgement), with a live frame
  when they changed; `nonconforming` reads them for the hub's central pull request state. A report without `text` (not
  judged) keeps what is stored. The device tells the task's live main session itself, once per text (`agent_runner.
  github.watch`), and `github.merge` and auto-merge refuse such a pull request on their own reads.
- **The state from the hub's reader** (ADR-1316 work package P3, ADR-1137): the hub keeps the pull requests of the
  core repositories itself (`hub.core_pull`), so the watching device does not read their state at GitHub. A link is a
  sealed tag, so the hub learns which pull request it is only from the device: a report item of a link of a workgroup
  of the core organization (`AGENT_HUB_CORE_REPOS_ORG`) names it in the clear (`pull {repo, number}`) when the
  repository is one the assignment lists (`core_repos`, the coordinated core repositories, the coordinated subset of
  what `GET /v1/device/core-repos`
  lists, ADR-1137 section 6); the hub keeps it on the link's watch row (`repo_id`, `number`, by the
  report's set-based writes, also item by item, no statement of its own) only for a listed coordinated core repository
  of the core organization, and ignores every other name. The device's name is never taken as the binding: the
  assignment joins a kept pull request to the reader's row only while the hub's own records tie it to the link's
  watching task (`hub.core_pull_task`: the task's involvement of ADR-1137 section 6 or its title prefix); a kept one
  they do not tie gets no state. While the reader keeps the repository current (`reader` `ok`, no read
  error or failure), the item carries `pull` with the **hub's** state of the link (`_derived`: `merged` or `closed`,
  `checking` while GitHub's merge state is not computed for the current head and base, else `conflict` or `clean`),
  the branches, the head, the base tip of a conflict and whether the title and text are due to be judged again
  (`text_due`: the reader's head, base, GitHub's recorded base or its `updated_at` moved since the mark the last
  judgement was made under, `text_mark` on the watch row). The device decides none of it: it reports that state, and
  reads GitHub only for what the hub asks it to - the title and text while `text_due` (P7; an older runner also its
  keeper's merge for a conflict's files, which ADR-1316 P9a removed: a newer one tells a conflict with no read), whose
  judgement it reports with the mark (`Item.text_mark`). While the switch `rounds_from_hub` or `pr_outcomes_book` is
  on (ADR-2032) the assignment reads three more columns of the rows it joins already (`_ASSIGNED_ENDS`), and
  while the reader's row is at most `pulls.device_pull.FRESH_S` old (ADR-1490's `GREATEST(read_at, reconciled_at)`)
  `pull` names `ended_at` (GitHub's `merged_at` of a merge, else null) and `served_until` (that time plus `FRESH_S`),
  which the device's outcome round takes instead of its own read until then (`_pull_state`). While `pr_outcomes_book` is
  on, `pull` also names `covered` and `covered_ended_at` (GitHub's time of a merge whatever the row's age, of a close
  only from a current row, `_covered`): the hub books the link's outcome itself (`agent_hub.tasks.hub_booking`), and
  the device reads nothing of it at GitHub. A current row also names the hub's own judgement of a due title and text
  (`agent_hub.contexts.watch_text`): `text_kept` where the facts of auto-merge say that they keep the rule, which the
  device reports under the mark with no read, `text_due` false while the hub's build of those facts is outstanding, and
  `changed_files`, the reader's count for the head. Both off, the statement and the item are those of before. Every item
  carries `core`; a link of a listed repository whose item carries no `pull` (before its first report named it, while
  the reader does not keep the repository current, or while the hub's records do not tie its named pull request to
  the watching task) is reported `checking` and read by no device (ADR-1316 section 5: no device fallback); past the
  bound its `untold` names the hub's own reason (`reader` with `read` for the reader's state, `untied` for a name its
  records do not tie; "Bound"), never the device's `pending`. The hub hands no such link to a device to read: since
  the follow-up of #1968 no item carries `unbound`, which a runner of version 10 read at GitHub. A link of another
  organization, or of a repository the reader does not read, which this coordination does not cover yet (of D-2 of
  ADR-1316 only the end of a closed task's link is built, `agent_hub.pulls.linked`), is read by the device as before. A
  runner before P3 works unchanged: it ignores `core`, `pull` and `core_repos` and names no pull request.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache
from typing import Any, Literal, cast, get_args
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, TRY_AUDIT_LOCK, AuditRow, append_audit, held, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import hubfacts, reads
from agent_hub.automerge import store as automerge
from agent_hub.contexts import watch_text
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import DeviceView
from agent_hub.dfx_app import display
from agent_hub.features import PR_OUTCOMES_BOOK, ROUNDS_FROM_HUB, Switches
from agent_hub.merging import requests as merge_requests
from agent_hub.models.limits import RUNNER_REFUSED_TIME
from agent_hub.openpulls.wakes import (
    CONFLICT,
    GUARD_AFTER,
    REPEAT_AFTER,
    given_sql,
    gone,
    ordered_session,
    used_up,
)
from agent_hub.pulls import held as reader_rule
from agent_hub.pulls.device_pull import FRESH_S
from agent_hub.records.kinds import OFF as RECORDS_OFF
from agent_hub.scheduler import health, load
from agent_hub.scheduler.core import AFTER_ANSWER, Decision, after_answer
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import ENDING, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, ROW_LOCK, TaskRow, lock_task
from agent_hub.tasks import obligations

Connection = psycopg.Connection[Any]
AUDIT = "pr.conflict"
WAKE_REASON = prompts.BRANCH_REASON
"""The reason of the first transition of a main session the hub starts for a conflict notice (module docstring); one
of `prompts.RETRY_REASONS`, so the session takes over the prompts its predecessor did not deliver."""
ASSIGNED_MAX = 500
"""The links one read assigns at most, the least recently reported first (`polled_at`, never reported before all): a
device with more watches the rest in its next reads, as its reports - also `checking` ones - move the reported ones to
the end."""
NOTICES_MAX = 50
"""The waiting notices one read hands out at most (of links read with their last report first, then the oldest)."""
ITEMS_MAX = 100
"""The items of one report."""
STARTS_PER_REPORT = 1
"""The most tasks one report starts a main session for (`_lock`, ADR-2431): each start creates a session, its first
transition, its audit and the routing of its prompts inside the request, so the report's cost grew with its starts up
to `ITEMS_MAX`, also with every placement after the answer. A start costs about 40 statements in the request (the
checks of `_wake`, the item of its task read alone in `_one`, `create_main_session` with the task's state, frames and
attention record), about 9 ms on a one-core test VM: with five starts a report of `ITEMS_MAX` notices made 238 to 241
statements and took 87.5 to 97.5 ms at the hub, about half of its time in its starts; with two it made 114 to 115
statements and took 59.9 to 73.1 ms (#2638), later 119 to 120 statements and up to 105.2 ms on a slower test VM
(#3005, V17). So a report starts one task, which leaves it room on a slow machine as well. Only a task the conditions
of a start admit counts (`_startable`): a task they refuse takes no place, so refused tasks ahead in the items never
keep a later one from its start. The notice of a task beyond the bound is kept, answered `waits` and started by one of
the device's next reports, which name the conflict again while it is untold (as
`automerge.store.HAND_OVERS_PER_REPORT` bounds the hand-overs of a report)."""
STATES = ("clean", "conflict", "checking", "merged", "closed")
ENDED_STATES = ("merged", "closed")
"""A pull request that ended (a closed one the watch reported may be reopened and stays assigned; a merged one is never
assigned again, nor is a link with an outcome of `POST /v1/device/pr-outcomes`, `merged` or `closed`, until that
route reports it open again - except while its auto-merge outcome is pending, module docstring)."""
NEWEST_MAIN = (
    "SELECT s.id, s.state, s.device_id FROM hub.session s WHERE s.task_id = {task} AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
TELL_AFTER_S = 300
"""A conflict of an open task whose current key no session of the task was told of, untold for this long since
`conflict_at` (`_watch`: newer keys of a conflict nobody was told of do not restart it) (two ticks of the device,
`agent_runner.github.events.TICK_S`, and a margin), or for which a notice waits (`hub.pr_link_notice`), is ordered told:
its assignment item carries `tell` true, and an older device tells the session itself in every live state instead of
leaving an idle or suspended one to the branch keeper's round (module docstring, "Bound"); a device without the keeper
(ADR-1316 P9a) tells every live session itself and needs no `tell`."""
BOUND_S = 900
"""The bound (ADR-608, "Worst-case delay"): a link of an open task whose current conflict no session of the task was
told of for this long, or that no report read for this long, is `untold` with its reason (`untold`), shown with the
link and audited once per reason (`untold_link`)."""
WORKING_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts", "asked")
"""The roles of `hub.pr_involvement` (ADR-650) by which a task works on a pull request; a link whose own task is closed
is watched for the open task that took part in it last in one of them (module docstring, "Adopted links")."""
DeviceReason = Literal[
    "pending",
    "unopened",
    "owner_gone",
    "no_owner",
    "identity",
    "not_connected",
    "repo_not_allowed",
    "quota",
    "github",
    "failed",
    "handed",
    "waiting",
    "in_turn",
    "keeper",
]
DEVICE_REASONS: tuple[str, ...] = get_args(DeviceReason)
"""Why the device's report did not read the link (`checking`: `pending` GitHub or the merge has not settled it,
`unopened` the device cannot open the link or holds no record of its session, `owner_gone`/`no_owner` nobody's
records act, `identity`/`not_connected` no GitHub identity of the task, `repo_not_allowed` outside the workgroup's
repositories, `quota` the account's quota is kept for persons, `github` GitHub refused the read, `failed` another
failure) or did not tell its conflict (`conflict`: `handed` handed and not taken yet, `waiting` a person's prompt, a
pause or the session's lock comes first, `in_turn` the session in its turn took the conflict of an earlier head,
`keeper` left to the branch keeper's round). Stored with the link's state (`pr_link_watch.reason`)."""
UNOPENED = "unopened"
"""The device reason of a link the device cannot open (`DEVICE_REASONS`): it hands no `tell` of its report's answer to
the session, so the report keeps the auto-merge notice the hub keeps (`automerge.Report.unopened`)."""
TEXT_CODES = (
    "details_unclosed",
    "summary_missing",
    "summary_labels",
    "summary_too_long",
    "section_unknown",
    "section_repeated",
    "section_too_long",
    "section_missing",
    "section_line_missing",
    "section_line_repeated",
    "section_line_empty",
    "section_line_none_reason",
    "docs_only_impact",
    "title_prefix",
    "review_mixed",
    "review_unmarked",
    "local_ci_report_invalid",
)
"""The codes a device reports for a pull request text (`Item.text`): the comment gate's `text_rules.CODES` (a test
compares them; the hub does not import the runner)."""
TextCode = Literal[
    "details_unclosed",
    "summary_missing",
    "summary_labels",
    "summary_too_long",
    "section_unknown",
    "section_repeated",
    "section_too_long",
    "section_missing",
    "section_line_missing",
    "section_line_repeated",
    "section_line_empty",
    "section_line_none_reason",
    "docs_only_impact",
    "title_prefix",
    "review_mixed",
    "review_unmarked",
    "local_ci_report_invalid",
]
HUB_REASONS = (
    "unsealed",
    "no_session",
    "unplaced",
    "device_away",
    "session_ended",
    "reader",
    "untied",
    "unreported",
    "untold",
    "unread",
)
"""Why a link is `untold`, decided by the hub from its own rows before a device's reason (`_reason`); `reader`: the
hub's reader does not keep the repository of the link's covered pull request current (module docstring, "The state
from the hub's reader"), named with its cause (`read`, `_reader`); `untied`: the link names a pull request of a covered
repository that the hub's records do not tie to the watching task, which no device reads."""
_PENDING = automerge.OUTCOME_PENDING.format(link="l")


_WATCHER = (
    " LEFT JOIN LATERAL (SELECT i.task_id, i.sealed, i.session_id, i.user_id FROM hub.pr_involvement i"
    " JOIN hub.task it ON it.id = i.task_id WHERE t.state = 'closed' AND l.outcome IS NULL"
    f" AND NOT {_PENDING} AND i.wg_id = l.wg_id AND i.epoch = l.epoch AND i.tag = l.tag AND it.state <> 'closed'"
    " AND i.role IN ({roles}) ORDER BY i.at DESC, i.id DESC LIMIT 1) i ON true"
).format(roles=", ".join(f"'{role}'" for role in WORKING_ROLES))
"""The open task a link of a closed task is watched for (`i`, none for a link of an open task or with a pending
auto-merge outcome): with `hub.pr_link l` and its `hub.task t`; the watching task is `_TASK`."""


def watching_sql(link: str) -> str:
    """The open task the link `link` (an alias of `hub.pr_link`) of a closed task is watched for (`_WATCHER`, module
    docstring "Adopted links") as an SQL expression, null for any other link: no outcome, no pending auto-merge outcome,
    and the open task with the newest `hub.pr_involvement` row of the link in a working role. The job
    `contexts.link_states` stores it, and a task's list and its total read the stored value."""
    pending = automerge.OUTCOME_PENDING.format(link=link)
    roles = ", ".join(f"'{role}'" for role in WORKING_ROLES)
    return (
        f"CASE WHEN {link}.outcome IS NULL AND NOT {pending}"
        f" AND EXISTS (SELECT 1 FROM hub.task lt WHERE lt.id = {link}.task_id AND lt.state = 'closed')"
        " THEN (SELECT i.task_id FROM hub.pr_involvement i JOIN hub.task it ON it.id = i.task_id"
        f" WHERE i.wg_id = {link}.wg_id AND i.epoch = {link}.epoch AND i.tag = {link}.tag AND it.state <> 'closed'"
        f" AND i.role IN ({roles}) ORDER BY i.at DESC, i.id DESC LIMIT 1) END"
    )


_TASK = "COALESCE(i.task_id, l.task_id)"
WATCHER, WATCHING_TASK = _WATCHER, _TASK
"""`_WATCHER` and the watching task `_TASK`, imported by the outcome comparison of ADR-1316 P8
(`agent_hub.tasks.hub_outcomes`). The assignment hands the watching task it read per link to auto-fix
(`agent_hub.autofix.store.fixing`, ADR-1088 section 6), so an item names the pull requests the orders of the task this
watch watches the link for fix, without a second join of the links."""
_OPEN = "(t.state <> 'closed' OR i.task_id IS NOT NULL)"
_TOLD = f"CASE WHEN ts.task_id = {_TASK} THEN w.told_key END"
"""The conflict a session of the watching task was told of: a key a session of another task took (the closed task
whose link an open task adopted) is none."""
_CONFLICT_AT = "GREATEST(w.conflict_at, w.conflict_since)"
"""The time the current conflict of `hub.pr_link_watch w` counts from as untold: `conflict_at`, the first report of
the conflict, or of the first key after one a session of the watching task was told of (`_watch`). A row the previous
hub code writes during the deployment keeps `conflict_at` as it was (that code does not know the column): a conflict
it starts after a settled state has a newer `conflict_since` than the `conflict_at` left from an earlier conflict, so
the later of both counts (PostgreSQL's `GREATEST` skips a null, so a row without
`conflict_at` counts from `conflict_since`). A newer key that code reports within a running conflict keeps
`conflict_since` and counts from the earlier key's `conflict_at`: told and bounded sooner, never later (migration
`20261212151132_pr_watch_bound`)."""
HUB_OUTCOME = obligations.HUB_OUTCOME
"""A link of `hub.pr_link l` whose outcome the hub settles from the watch's reports (module docstring, "Outcomes the
watch settles"):a device's link whose session ran `github.merge_base` on the pull request (`resolved_conflicts`) and
neither created nor adopted it - the link `involvement.register` made, which no device reports to
`POST /v1/device/pr-outcomes` (a device reports only the links of its own `github.create_pull_request`). Kept in
`agent_hub.tasks.obligations`, whose fix check leaves such a link out (its time is always the hub's)."""


def _pull_repo(task: str) -> str:
    """The first part of `_PULL_STATE`: the repository `cr` of a pull request the hub's records tie to the watching
    task, with `task` as the SQL expression of that task."""
    return (
        " LEFT JOIN LATERAL (SELECT true AS tied FROM hub.core_pull_task x WHERE x.repo_id = w.repo_id"
        f" AND x.number = w.number AND x.task_id = {task} LIMIT 1) x ON true"
        " LEFT JOIN hub.core_repo cr ON cr.id = w.repo_id AND x.tied AND cr.unlisted_at IS NULL AND cr.coordinated"
        " AND cr.read_error IS NULL AND cr.read_failure IS NULL AND cr.reader = 'ok'"
    )


_PULL_STATE = f"{_pull_repo(_TASK)} LEFT JOIN hub.core_pull cp ON cp.repo_id = cr.id AND cp.number = w.number"
"""The reader's row of a link's core pull request (`hub.pr_link_watch.repo_id` and `number`, module docstring "The
state from the hub's reader"): only of a pull request the hub's own records tie to the link's watching task
(`hub.core_pull_task`, `x`: a device names a pull request in the clear, the hub never takes its word for the binding),
of a listed coordinated repository whose newest read did not fail while the reader runs (`ok`). A state the reader does
not keep current is never served, and there is no device fallback: the device reports the link `checking` and reads it
nowhere (ADR-1316 section 5)."""
WATCHED_OPEN, PULL_STATE = _OPEN, _PULL_STATE
"""`_OPEN` (the link's own task is open, or an open task watches the adopted link) and `_PULL_STATE`, imported by the
outcome comparison of ADR-1316 P8 (`agent_hub.tasks.hub_outcomes`), so it covers exactly the links this watch serves the
reader's state for, with no second copy of the conditions."""
PULL_COLUMNS = (
    "cr.full_name, cp.number, cp.state, cp.head, cp.head_sha, cp.base, cp.mergeable, cp.mergeable_head_sha,"
    " coalesce((SELECT b.head_sha FROM hub.core_branch b WHERE b.repo_id = cp.repo_id AND b.name = cp.base"
    " AND b.unlisted_at IS NULL), cp.mergeable_base_sha), cp.mergeable_current, cp.updated_at, w.text_mark,"
    " cp.mergeable_base_sha"
)
"""The columns of `_PULL_STATE` an assignment item's `pull` is made of (`_pull_state`), in this order: the reader's row
and the mark of the last judgement of the title and text (`text_mark`). The base tip is the head the hub keeps of the
listed base branch (one probe of the unique key of `hub.core_branch`): the base GitHub records with its answer
(`mergeable_base_sha`) does not follow the branch, so a conflict told for it would hide the next one of the same head.
It stands in only for a base the hub lists no branch of (ADR-3826, #4601). The last column is that recorded base, for
`text_mark` alone: under the listed tip each push to a base would make the title and text of every open pull request
into it due again."""
END_COLUMNS = "cp.merged_at, cp.closed_at, GREATEST(cp.read_at, cr.reconciled_at)"
"""The three columns the assignment reads after `PULL_COLUMNS` only while the switch `rounds_from_hub` or
`pr_outcomes_book` is on (`_ASSIGNED_ENDS`, ADR-2032): GitHub's time of a merge and of a close, and how current the
reader's row is (the newer of its read and the repository's last complete reconciliation, ADR-1490, as
`pulls.device_pull` takes it). All three are of the rows the statement joins already: no statement and no join more."""


_SCOPE = "l.wg_id = ANY(%(wgs)s) AND l.sealed IS NOT NULL"
_SETTLED = (
    "(SELECT bool_or(r.role = 'resolved_conflicts') AND NOT bool_or(r.role IN ('created', 'adopted'))"
    " FROM hub.pr_involvement r WHERE r.wg_id = l.wg_id AND r.epoch = l.epoch AND r.tag = l.tag"
    " AND r.session_id = l.session_id AND r.role IN ('resolved_conflicts', 'created', 'adopted'))"
)
"""`HUB_OUTCOME` of a link `l` as one read of its rows of `hub.pr_involvement` (`pr_involvement_pull`): the link's
session resolved its conflicts and neither created nor adopted it; null, which counts as false, for a link without a
session or without such rows. As two `EXISTS` the planner read `hub.pr_involvement` whole, twice (before #2450)."""
_FOUND_COLUMNS = "l.wg_id, l.epoch, l.tag, l.created_at, l.sealed, l.task_id, l.session_id, l.linked_by"
_MINE = (
    f"SELECT t.id, n.id AS main, n.state FROM hub.task t JOIN LATERAL ({NEWEST_MAIN.format(task='t.id')}) n ON true"
    " WHERE t.wg_id = ANY(%(wgs)s) AND t.state <> 'closed' AND n.device_id = %(device)s"
)
"""The open tasks of the read's workgroups whose newest main session is on the reading device, with that session. The
workgroups change no row, because a link is always of its task's workgroup (`contexts.store.new_link`, `link_by_user`)
and `_FOUND` takes only links of these; without them the read looked up the newest main session of every open task of
the hub."""
_FOUND = (
    f"SELECT {_FOUND_COLUMNS}, m.main, m.state AS main_state, true AS task_open, false AS pending"
    f" FROM mine m JOIN hub.pr_link l ON l.task_id = m.id WHERE {_SCOPE} AND NOT {_PENDING}"
    f" AND (l.outcome IS NULL OR (l.outcome = 'closed' AND {_SETTLED}))"
    " UNION ALL SELECT l.wg_id, l.epoch, l.tag, l.created_at, i.sealed, i.task_id, i.session_id, i.user_id, n.id,"
    f" n.state, true, false FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id{_WATCHER}"
    f" JOIN LATERAL ({NEWEST_MAIN.format(task='i.task_id')}) n ON true"
    f" WHERE {_SCOPE} AND l.outcome IS NULL AND t.state = 'closed' AND n.device_id = %(device)s"
    f" UNION ALL SELECT {_FOUND_COLUMNS}, n.id, n.state, t.state <> 'closed', true FROM hub.auto_merge_state a"
    " JOIN LATERAL (SELECT * FROM hub.pr_link l WHERE l.wg_id = a.wg_id AND l.epoch = a.epoch AND l.tag = a.tag"
    " LIMIT 1) l ON true"
    f" JOIN hub.task t ON t.id = l.task_id JOIN LATERAL ({NEWEST_MAIN.format(task='l.task_id')}) n ON true"
    f" WHERE (a.state = 'merging' OR (a.untold IS NOT NULL AND t.state <> 'closed')) AND {_SCOPE}"
    " AND n.device_id = %(device)s"
)
"""The links the reading device watches, whatever their watch says (ADR-1191), in three parts no link is in twice: the
links of its open tasks (`_MINE`) without an outcome, or `closed` with `HUB_OUTCOME` (`_SETTLED`); the links of closed
tasks an open task of the device adopted (`_WATCHER`); and the links whose auto-merge outcome is pending
(`automerge.OUTCOME_PENDING`: `merging`, of an open task or a closed one, or the notice of an outcome the hub took
itself not handed over yet, of an open task only; the third part repeats that condition with its own task row).
Found from the device, not by reading every open link of its workgroups and dropping those of the other devices at the
end (before #2703), it reads what one device watches."""
_WATCH_COLUMNS = (
    "w.state, w.told_session_id, w.told_key, w.checked_at, w.conflict_key, w.conflict_at, w.conflict_since,"
    " w.polled_at, w.repo_id, w.number, w.text_mark"
)


def _in_order(link: str) -> str:
    """The order of the assignment's page: the links the reports read longest ago first; `link` the alias of the
    link's own columns, `w` that of its watch."""
    return (
        f' ORDER BY w.polled_at ASC NULLS FIRST, {link}.created_at DESC, {link}.epoch DESC, {link}.tag COLLATE "C" DESC'
    )


def _assignment(columns: str, *, judged: bool = False) -> str:
    """The assignment's one statement with the `pull` columns `columns` and, with `judged`, what `watch_text.COLUMNS`
    reads (module docstring, "Assignment"), with the parameters `wgs`, `device` and `max`: the page of the links the
    device watches (`_FOUND`) whose watch is not `merged` or whose auto-merge outcome is pending, and only for the links
    of that page the told session, the waiting notice and the reader's row of the pull request (`_PULL_STATE`). Each
    read of one row by its key is a `LATERAL` with `LIMIT 1`, so the plan never reads a whole table for the page (every
    kept pull request, about 4 ms). It answers exactly what one condition over every link of the workgroups answered
    (`test_pr_watch_assigned_volume.py`)."""
    page = (
        "SELECT f.wg_id, f.epoch, f.tag, f.created_at, f.sealed, f.task_id, f.session_id, f.linked_by, f.main,"
        f" f.main_state, f.task_open, {_WATCH_COLUMNS}{', w.text_at' if judged else ''} FROM found f"
        " LEFT JOIN LATERAL (SELECT * FROM hub.pr_link_watch w"
        " WHERE w.wg_id = f.wg_id AND w.epoch = f.epoch AND w.tag = f.tag LIMIT 1) w ON true"
        f" WHERE f.pending OR w.state IS DISTINCT FROM 'merged'{_in_order('f')} LIMIT %(max)s"
    )
    return (
        f"WITH mine AS MATERIALIZED ({_MINE}), found AS ({_FOUND})"
        " SELECT w.wg_id, w.epoch, w.tag, w.sealed, w.task_id, w.session_id, w.linked_by, w.main, w.main_state,"
        " w.state, CASE WHEN ts.task_id = w.task_id THEN w.told_key END, w.checked_at, w.conflict_key,"
        f" {_CONFLICT_AT}, w.task_open,"
        " EXISTS (SELECT 1 FROM hub.pr_link_notice p WHERE p.wg_id = w.wg_id AND p.epoch = w.epoch AND p.tag = w.tag"
        f" AND p.task_id = w.task_id), {columns} FROM ({page}) w"
        " LEFT JOIN LATERAL (SELECT s.task_id FROM hub.session s WHERE s.id = w.told_session_id LIMIT 1) ts ON true"
        f"{_pull_repo('w.task_id')} LEFT JOIN LATERAL (SELECT * FROM hub.core_pull cp WHERE cp.repo_id = cr.id"
        f" AND cp.number = w.number LIMIT 1) cp ON true{watch_text.JOIN if judged else ''}{_in_order('w')}"
    )


_ASSIGNED = _assignment(PULL_COLUMNS)
"""The assignment while the switch `rounds_from_hub` is off: the columns of before ADR-2032."""
_ASSIGNED_ENDS = _assignment(f"{PULL_COLUMNS}, {END_COLUMNS}, {watch_text.COLUMNS}", judged=True)
"""The assignment while the switch `rounds_from_hub` or `pr_outcomes_book` is on: `END_COLUMNS` after `PULL_COLUMNS`,
then the hub's own judgement of the title and text (`watch_text.COLUMNS`)."""
_NOTICES = (
    "SELECT p.wg_id, p.epoch, p.tag, p.task_id, p.conflict_key, p.sealed, n.id FROM hub.pr_link_notice p"
    " JOIN hub.pr_link l ON l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag"
    " JOIN hub.task t ON t.id = p.task_id"
    " JOIN hub.pr_link_watch w ON w.wg_id = p.wg_id AND w.epoch = p.epoch AND w.tag = p.tag"
    f" JOIN LATERAL ({NEWEST_MAIN.format(task='p.task_id')}) n ON true"
    " WHERE p.wg_id = ANY(%s) AND n.device_id = %s AND n.state <> ALL(%s) AND t.state <> 'closed'"
    " AND l.outcome IS NULL AND w.state = 'conflict'"
    ' ORDER BY w.polled_at > w.checked_at, p.created_at, p.epoch, p.tag COLLATE "C" LIMIT %s'
)
"""The kept notices of open tasks whose link is still in a conflict (never one of an ended pull request or of a
resolved conflict), those of links the device read with its last report first: a link it could not read then
(`checking`: `polled_at` is past `checked_at`) cannot take its notice now, so it never holds the page of `NOTICES_MAX`
against a notice that can be handed out.
A notice of a conflict that a newer one replaced since is still handed out: the device hands its
text only for the conflict it names and otherwise takes only the person sealed into it (a session the hub started has
no turn of its own, and the head may move while it starts)."""
_LINK = (
    f"SELECT {_TASK}, CASE WHEN i.task_id IS NULL THEN t.state ELSE 'open' END, n.id, n.state, n.device_id, t.org_id,"
    f" {_PENDING} FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id{_WATCHER}"
    f" LEFT JOIN LATERAL ({NEWEST_MAIN.format(task=_TASK)}) n ON true"
    " WHERE l.wg_id = %s AND l.epoch = %s AND l.tag = %s"
)
"""The watching task of a link (its own, else the open task that adopted it, `_WATCHER`), that task's state (an
adopting task is open), its newest main session, the organization and whether its auto-merge outcome is pending."""


@dataclass(frozen=True)
class Item:
    """One item of `POST /v1/device/pr-watch` (module docstring, "Report")."""

    wg_id: str
    epoch: int
    tag: str
    state: str
    conflict_key: str | None
    told_session_id: str | None
    notice: str | None
    auto_merge: automerge.Report | None = None
    """The attempt outcome of a candidate for auto-merge (ADR-695 section 10, module docstring); the facts are the
    hub's own (ADR-1316 P5)."""
    reason: str | None = None
    """Why the report did not read the link or did not tell its conflict (`DEVICE_REASONS`), None when it gave none."""
    text: tuple[str, ...] | None = None
    """The codes of the rules the pull request's title and text break (`TEXT_CODES`, empty: they keep the rule), None
    when the device did not judge them this round (module docstring, "Pull request text")."""
    pull: tuple[str, int] | None = None
    """The link's pull request in the clear (`owner/name`, number), named by the device only for a link of a workgroup
    of the core organization and a core repository (module docstring, "The state from the hub's reader"); None when it
    named none."""
    text_mark: str | None = None
    """The `text_mark` of the assignment's `pull` the device judged the title and text under this round (module
    docstring, "The state from the hub's reader"), None when it judged none so."""
    reminded: datetime | None = None
    """The session took the prompt the assignment's `remind` asked for, which names this conflict (module docstring, "A
    conflict that stands still"): the time `remind` named, in milliseconds; None when it took none."""
    told_at: datetime | None = None
    """When the session was told, where the hub's own prompt told it (`_told_by_hub`); None: with this report."""
    head: str | None = None
    """The head of `pull` the device read the state on, which `conflict_key` stands for; None when it named none (an
    older runner), which then counts as the head the hub knows."""


TOLD_HEAD = "COALESCE(w.told_head, p.head_sha) = p.head_sha"
"""The SQL condition that what a watch row `w` keeps as told was told of the present head of its core pull request `p`:
a prompt of an earlier head tells nothing of a later one, also where its report comes after the push. A row told before
the hub kept the head names none and counts as before."""


def _derived(
    state: str, mergeable: str | None, *, head_sha: str, merge_head: str | None, merge_base: str | None, current: bool
) -> str:
    """The watch's state of a pull request as the hub's reader keeps it (module docstring, "The state from the hub's
    reader"): `merged` or `closed` when it ended, `checking` while GitHub's merge state is not computed for the current
    head and base, else `conflict` or `clean` - GitHub's answer for exactly that head and base tip."""
    if state in ENDED_STATES:
        return state
    if mergeable is None or not current or merge_head != head_sha or merge_base is None:
        return "checking"
    return mergeable


def text_mark(head_sha: str, base: str, updated: datetime, base_sha: str | None) -> str:
    """What a judgement of the title and text of a pull request the hub's reader keeps depends on, as the hub sees it:
    the head, the base branch, GitHub's `updated_at` (an edit of the title or text moves it), the base GitHub recorded
    with its answer (`base_sha`; it does not move with each push to the branch) and the version of the check itself
    (`hubfacts.TEXT_VERSION`), as one SHA-256 in hex (module docstring, "The state from the hub's reader")."""
    seen = "\n".join((head_sha, base, format_time(updated), base_sha or "", hubfacts.TEXT_VERSION))
    return hashlib.sha256(seen.encode()).hexdigest()


def _pull_state(row: Sequence[Any], *, now: datetime | None = None, covered: bool = False) -> dict[str, Any] | None:
    """`pull` of an assignment item (`PULL_COLUMNS`, the last 13 columns of `row`), None while the hub keeps no
    current state of a pull request its records tie to the link (module docstring, "The state from the hub's reader"):
    the hub's own state of the link (`_derived`), the branches, the head, the base tip of a conflict, and whether the
    title and text are due to be judged again (`text_due`: the reader's state moved since the mark of the last
    judgement, `text_mark`). With `now` (the switch `rounds_from_hub` or `pr_outcomes_book` on, `row` of
    `_ASSIGNED_ENDS`: `PULL_COLUMNS`, `END_COLUMNS` and `watch_text.COLUMNS`) and a row at most `FRESH_S` old at `now`
    (`pulls.device_pull`'s bound), the item names `ended_at`, GitHub's `merged_at` of a merged pull request (a merge is
    final), else null, and `served_until`, the row's time plus `FRESH_S`: until then the device's outcome round takes a
    merge with its time, or the open state, instead of reading the pull request (`agent_runner.contexts.outcomes`), and
    it reads a close at GitHub itself. A row older than that names neither, so the device reads GitHub as before.
    Such a row also names the hub's own judgement of a due title and text and the count of the changed files
    (`watch_text.served`).
    `covered` (the switch `pr_outcomes_book` on, with `now`): the item also names `covered` and `covered_ended_at`
    (`_covered`)."""
    judged = row[-watch_text.WIDTH :]
    if now is not None:
        row = row[: -watch_text.WIDTH]
    ends = row[-3:] if now is not None else (None, None, None)
    *columns, recorded = row[-16:-3] if now is not None else row[-13:]
    repo, number, state, head, head_sha, base, mergeable, merge_head, merge_base, current, updated, kept = columns
    if repo is None or number is None:
        return None
    derived = _derived(
        state, mergeable, head_sha=head_sha, merge_head=merge_head, merge_base=merge_base, current=bool(current)
    )
    mark = text_mark(head_sha, base, updated, recorded)
    found: dict[str, Any] = {
        "repo": repo,
        "number": number,
        "state": derived,
        "head": head,
        "head_sha": head_sha,
        "base": base,
        "base_sha": merge_base if derived == "conflict" else None,
        "text_due": derived not in ENDED_STATES and kept != mark,
        "text_mark": mark,
    }
    merged_at, closed_at, as_of = ends
    until = None if as_of is None else as_of + timedelta(seconds=FRESH_S)
    fresh = now is not None and until is not None and now <= until
    if fresh and until is not None:
        found["ended_at"] = format_time(merged_at) if derived == "merged" and merged_at is not None else None
        found["served_until"] = format_time(until)
        if found["text_due"] and now is not None:
            found.update(watch_text.served(judged, head_sha=head_sha, base=base, updated=updated, now=now))
    if covered and now is not None:
        found.update(_covered(derived, merged_at, closed_at if fresh else None))
    return found


def _covered(derived: str, merged_at: datetime | None, closed_at: datetime | None) -> dict[str, Any]:
    """`covered` and `covered_ended_at` of an item's `pull` while the switch `pr_outcomes_book` is on (ADR-2032): the
    hub covers the outcome of the link and books it itself (`agent_hub.tasks.hub_booking`), so the device's outcome
    round reads nothing of it at GitHub. `covered_ended_at` is GitHub's time of the merge of a merged pull request
    whatever the age of the reader's row (a merge is final) and of the close of a closed one only from a current row
    (`closed_at`, None from an outdated row: a pull request may be reopened, and an outdated close never counts as
    ended), null while open or without such a time; the open state and the close the device takes only until
    `served_until`."""
    ended = {"merged": merged_at, "closed": closed_at}.get(derived)
    return {"covered": True, "covered_ended_at": None if ended is None else format_time(ended)}


def _tell(row: tuple[Any, ...], now: datetime) -> bool:
    """`tell` of an assignment row (`TELL_AFTER_S`): an open task's conflict whose current key no session of the task
    was told of, for which a notice waits or that is untold for `TELL_AFTER_S`."""
    state, told, key, since, task_open, noticed = row[9], row[10], row[12], row[13], row[14], row[15]
    if not task_open or state != "conflict" or told == key:
        return False
    return bool(noticed) or cast(datetime, since) <= now - timedelta(seconds=TELL_AFTER_S)


@cache
def _guarded_sql() -> str:
    """The links of `k` the hub gave a prompt of the present conflict itself (module docstring, "Once per conflict"):
    the session it was for, the time of its order and whether the session got it. Counted are the guard's orders for the
    present head that it did not take back and the conflict job of the coordinator mode (`coordinator.store.
    CONFLICT_JOB`), each of the watching task and made since the last clean read, once handed, or for `REPEAT_AFTER`
    while it waits for the session `k.main` (null: that one ended, so it takes nothing). A pull request the mode drives
    counts without any (`coordinator.store.driven`), with no session and the present time. Where a report names the head
    it read (`k.head`), only while that is the present one. By the key of the watch row,
    the unique key of the pull request, the indexes `core_pull_order_head` and `core_pull_task_pull` and the key of the
    mode."""
    from agent_hub.coordinator.store import (  # noqa: PLC0415 - the coordinator area imports this one
        CONFLICT_JOB,
        driven,
    )

    leads = driven(repo="r.full_name", repo_id="p.repo_id", number="p.number")
    return (
        "SELECT k.wg, k.epoch, k.tag, x.session, x.ordered_at, x.delivered_at IS NOT NULL"
        " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[], %(mains)s::uuid[],"
        " %(heads)s::text[]) k(wg, epoch, tag, task, main, head)"
        " CROSS JOIN LATERAL (SELECT o.repo_id, o.number, o.clean_at AS clean"
        " FROM hub.pr_link_watch o WHERE o.wg_id = k.wg AND o.epoch = k.epoch AND o.tag = k.tag LIMIT 1) w"
        " JOIN hub.core_pull p ON p.repo_id = w.repo_id AND p.number = w.number"
        " AND COALESCE(k.head, p.head_sha) = p.head_sha"
        " JOIN hub.core_repo r ON r.id = p.repo_id"
        f" CROSS JOIN LATERAL (SELECT y.* FROM (SELECT {ordered_session('o')} AS session, o.ordered_at,"
        " o.delivered_at, false AS driven"
        " FROM hub.core_pull_order o WHERE o.repo_id = p.repo_id AND o.number = p.number AND o.head_sha = p.head_sha"
        f" AND o.task_id = k.task AND o.kind IN ('notice', 'start') AND o.next_step = '{CONFLICT}' AND NOT {gone('o')}"
        f" UNION ALL SELECT j.*, false FROM ({CONFLICT_JOB}) j"
        f" UNION ALL SELECT NULL::uuid, %(now)s::timestamptz, NULL::timestamptz, true WHERE {leads}) y"
        " WHERE y.driven OR (y.ordered_at > COALESCE(w.clean, '-infinity'::timestamptz)"
        " AND (y.delivered_at IS NOT NULL OR (y.ordered_at > %(since)s AND COALESCE(y.session, k.main) = k.main)))"
        " ORDER BY y.delivered_at IS NULL, y.ordered_at DESC LIMIT 1) x"
    )


Conflicting = tuple[str, int, str, UUID, UUID | None, str | None]
"""A link in conflict as `_guarded` takes it: its key, the watching task, that task's main session unless it ended, and
the head the conflict was read on (None: the present one)."""


def _guarded(
    connection: Connection, links: Sequence[Conflicting], now: datetime
) -> dict[tuple[str, int, str], tuple[UUID | None, datetime, bool]]:
    """`_guarded_sql` for each of `links`, by the link: the session, the time of the order and whether it was handed.
    Nothing is read for none."""
    if not links:
        return {}
    named = {
        "wgs": [link[0] for link in links],
        "epochs": [link[1] for link in links],
        "tags": [link[2] for link in links],
        "tasks": [link[3] for link in links],
        "mains": [link[4] for link in links],
        "heads": [link[5] for link in links],
        "since": now - REPEAT_AFTER,
        "now": now,
    }
    rows = connection.execute(_guarded_sql(), named).fetchall()
    return {(str(row[0]), int(row[1]), str(row[2])): (row[3], row[4], bool(row[5])) for row in rows}


REMIND_NAMED = 50
"""The most conflicts one prompt names, those told longest ago first."""
REMIND_TEXT = (
    "These pull requests of this task still conflict with their base and their heads have not moved since you were"
    " told: {pulls}. If this task still works on them, fix each one now with a signed merge commit of its base into its"
    " branch (for a pull request from a fork, its branch in the fork), never with a rebase or a forced push:"
    " github.merge_base (it names the conflicting files), resolve, github.commit with merge: true, github.push. Then"
    " run the checks your repository's rules require for each new head; never wait for a base to stop moving."
)
"""The prompt of a session whose conflicts stand still (`remind_text` of the assignment). `{pulls}` is the one place the
device fills, with the names of the pull requests: a link is sealed, so the hub cannot name it (ADR-608 section 7)."""
RESTING = ("idle", "suspended")
PENDING_OPERATIONS = ("accepted", "executing")
"""The states of an operation a session waits for, as the guard counts them (`agent_hub.openpulls.store`, which builds
on this module)."""


def _person_since(task: str, told_at: str) -> str:
    """The SQL condition that a person wrote to the task `task` after `told_at` (SQL expressions), which starts the
    counts of the reminders anew as it does the guard's (`openpulls.wakes.given`)."""
    from agent_hub.attention.store import person_input  # noqa: PLC0415 - the attention area imports this one

    return f"COALESCE({person_input(task)} > {told_at}, false)"


@cache
def _standing_sql() -> str:
    """The told conflicts of `_reminders` with the time of their last prompt, the oldest first: none of a pull request
    of a core repository, none whose reminders are used up (`used_up`), and none while an agent or an operation of the
    task works or after a person stopped or interrupted its newest main session, as the guard leaves such a task alone
    (`agent_hub.openpulls.store._LEFT`). Scalar subqueries with `LIMIT 1`, so each is one probe by the task and never a
    hash over every running session or operation; the input of a person is read only for a conflict at the limit."""
    spent = used_up("w.reminders", "w.reminders_total")
    return (
        "SELECT k.wg, k.epoch, k.tag, k.task, w.told_at"
        " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[], %(mains)s::uuid[])"
        " k(wg, epoch, tag, task, main)"
        " CROSS JOIN LATERAL (SELECT o.told_at, o.reminders, o.reminders_total FROM hub.pr_link_watch o"
        " WHERE o.wg_id = k.wg AND o.epoch = k.epoch AND o.tag = k.tag AND o.repo_id IS NULL AND o.told_at IS NOT NULL"
        " LIMIT 1) w"
        " CROSS JOIN LATERAL (" + failover.HELD_SQL.replace("%s", "k.main") + ") h(stopped, interrupted)"
        " WHERE NOT (h.stopped OR h.interrupted)"
        " AND (SELECT 1 FROM hub.session r WHERE r.task_id = k.task AND r.state = ANY(%(running)s) LIMIT 1) IS NULL"
        " AND (SELECT 1 FROM hub.operation c WHERE c.task_id = k.task AND c.state = ANY(%(pending)s) LIMIT 1) IS NULL"
        f" AND CASE WHEN {spent} THEN {_person_since('k.task', 'w.told_at')} ELSE true END"
        ' ORDER BY w.told_at, k.wg, k.epoch, k.tag COLLATE "C"'
    )


@cache
def _core_standing_sql() -> str:
    """The told conflicts of core pull requests a reminder of `_reminders` names beside those of `_standing_sql`, with
    the time of their last prompt: the ones the guard would tell the task again now (`agent_hub.openpulls.store`). The
    task is the responsible one of an own, open pull request whose next step is the conflict, no person has that step,
    the mode `coordinator` does not drive it, and the guard's wakes are not used up (`openpulls.wakes.given_sql`). Asked
    only for the tasks `_standing_sql` answered, so the task rests. By the keys of the rows, and the indexes the guard
    uses for the same facts."""
    from agent_hub import personwaits  # noqa: PLC0415 - as the next two, it reaches this area
    from agent_hub.automerge.owners import AUTHOR  # noqa: PLC0415
    from agent_hub.coordinator.store import driven  # noqa: PLC0415

    given = given_sql(repo="p.repo_id", number="p.number", task="k.task", step=f"'{CONFLICT}'")
    return (
        "SELECT k.wg, k.epoch, k.tag, k.task, w.told_at"
        " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[]) k(wg, epoch, tag, task)"
        " CROSS JOIN LATERAL (SELECT o.told_at, o.told_head, o.repo_id, o.number FROM hub.pr_link_watch o"
        " WHERE o.wg_id = k.wg AND o.epoch = k.epoch AND o.tag = k.tag AND o.told_at IS NOT NULL LIMIT 1) w"
        " JOIN hub.core_pull p ON p.repo_id = w.repo_id AND p.number = w.number AND p.state = 'open'"
        f" AND p.responsible_task = k.task AND {TOLD_HEAD}"
        " JOIN hub.core_repo r ON r.id = p.repo_id AND r.unlisted_at IS NULL AND r.coordinated"
        f" JOIN hub.core_pull_shown s ON s.pull_id = p.id AND '{CONFLICT}' = ANY(s.blockers)"
        " AND NOT 'superseded' = ANY(s.blockers) AND s.next <> 'person'"
        f" WHERE (lower(p.author) = lower(%(app)s) OR {AUTHOR}) AND NOT {personwaits.WAITS}"
        f" AND NOT {driven(repo='r.full_name', repo_id='p.repo_id', number='p.number')}"
        f" AND NOT (SELECT g.used FROM ({given}) g(used, limited))"
    )


def _ordered_at(task: str) -> str:
    """The SQL of the time of the guard's newest order for a conflict of the task `task` (an SQL expression) since
    `%(recent)s`, or of its hand-over, null without one: what it holds back is the next reminder (module docstring, "One
    reminder for a task"). By the index of `hub.core_pull_task` on the task and the index `core_pull_order_head`."""
    return (
        "(SELECT max(GREATEST(o.ordered_at, o.delivered_at)) FROM (SELECT DISTINCT ct.repo_id, ct.number"
        f" FROM hub.core_pull_task ct WHERE ct.task_id = {task}) q JOIN hub.core_pull_order o"
        f" ON o.repo_id = q.repo_id AND o.number = q.number WHERE o.task_id = {task} AND o.kind IN ('notice', 'start')"
        f" AND o.next_step = '{CONFLICT}' AND NOT {gone('o')}"
        " AND GREATEST(o.ordered_at, o.delivered_at) > %(recent)s)"
    )


def _reminded_at(task: str) -> str:
    """The SQL of the time a session of the task `task` (an SQL expression) last took a reminder, null without one; by
    the index `pr_link_watch_taken`."""
    return f"(SELECT max(c.reminded_at) FROM hub.pr_link_watch c WHERE c.reminded_task = {task})"


_CLOCKS = (
    f"SELECT k.task FROM unnest(%(tasks)s::uuid[]) k(task) WHERE COALESCE({_reminded_at('k.task')} <= %(recent)s, true)"
    f" AND {_ordered_at('k.task')} IS NULL"
)
"""The tasks whose last reminder or order of a conflict is older than `recent` (module docstring, "One reminder for a
task")."""


@cache
def _guard_waits_sql() -> str:
    """What `guard_waits` decides on: when the task last took a reminder, when the guard last ordered for a conflict of
    it, when the watch last told it the conflict of the pull request, and whether the watch will remind it of a conflict
    outside the core repositories. By the index `pr_link_task`, the keys and the index `pr_link_watch_pull`."""
    spent = used_up("w.reminders", "w.reminders_total")
    return (
        f"SELECT {_reminded_at('%(task)s')}, {_ordered_at('%(task)s')},"
        " (SELECT max(w.told_at) FROM hub.pr_link_watch w JOIN hub.session s ON s.id = w.told_session_id"
        " AND s.task_id = %(task)s JOIN hub.core_pull p ON p.repo_id = w.repo_id AND p.number = w.number"
        " WHERE w.repo_id = %(repo)s AND w.number = %(number)s AND w.repo_id IS NOT NULL"
        f" AND w.state = 'conflict' AND w.told_key = w.conflict_key AND {TOLD_HEAD}),"
        " EXISTS (SELECT 1 FROM hub.pr_link l JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch"
        " AND w.tag = l.tag JOIN hub.session s ON s.id = w.told_session_id AND s.task_id = l.task_id"
        " WHERE l.task_id = %(task)s AND l.outcome IS NULL AND l.sealed IS NOT NULL AND w.repo_id IS NULL"
        " AND w.state = 'conflict' AND w.told_key = w.conflict_key"
        f" AND CASE WHEN {spent} THEN {_person_since('l.task_id', 'w.told_at')} ELSE true END)"
    )


def guard_waits(connection: Connection, task_id: UUID, repo_id: UUID, number: int, now: datetime) -> datetime | None:
    """Until when the guard gives no notice of the standing conflict of the core pull request to the task (module
    docstring, "One reminder for a task"), None when it may: `REPEAT_AFTER` after the last reminder the task took, and
    while the watch is to name this conflict in its next one, `GUARD_AFTER` longer than that one is due. So a device
    that hands none keeps no conflict from the guard."""
    named = {"task": task_id, "repo": repo_id, "number": number, "recent": now - REPEAT_AFTER - GUARD_AFTER}
    row = cast(tuple[Any, ...], connection.execute(_guard_waits_sql(), named).fetchone())
    taken, ordered, told, expected = row
    until = None if taken is None else cast(datetime, taken) + REPEAT_AFTER
    if told is not None and expected:
        last = max(moment for moment in (told, taken, ordered) if moment is not None)
        until = cast(datetime, last) + REPEAT_AFTER + GUARD_AFTER
    return until if until is not None and until > now else None


@cache
def _reminded_sql() -> str:
    """The reminders a session took: the time of each conflict starts anew and the reminder counts, as the first one
    where a person wrote since the last prompt. Only a conflict that is still the told one and whose last prompt has the
    time the reminder was named with (`k.at`, in milliseconds as the assignment writes it), so a report that comes twice
    changes nothing. Each is answered by its key with its pull request and the head the reminder was for: the one the
    report names, else the one the conflict was told of."""
    fresh = _person_since("k.task", "w.told_at")
    return (
        "UPDATE hub.pr_link_watch w SET told_at = %(now)s, remind_limit_at = NULL, reminded_at = %(now)s,"
        " reminded_task = k.task, told_head = COALESCE(k.head, w.told_head),"
        " (reminders, reminders_total) = (SELECT CASE WHEN f THEN 1 ELSE w.reminders + 1 END,"
        f" CASE WHEN f THEN 1 ELSE w.reminders_total + 1 END FROM (SELECT {fresh}) x(f))"
        " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(tasks)s::uuid[], %(sessions)s::uuid[],"
        " %(keys)s::text[], %(ats)s::timestamptz[], %(heads)s::text[]) k(wg, epoch, tag, task, session, key, at, head)"
        " WHERE w.wg_id = k.wg AND w.epoch = k.epoch AND w.tag = k.tag AND w.told_key = k.key"
        " AND date_trunc('milliseconds', w.told_at) = k.at"
        " RETURNING w.wg_id, w.epoch, w.tag, w.repo_id, w.number, k.task, k.session, w.told_head"
    )


def _reminded(connection: Connection, taken: Sequence[tuple[Item, Watched]], now: datetime) -> list[tuple[Any, ...]]:
    """`_reminded_sql` for every `(item, its scope)` of `taken` in one statement, each link once; of each counted one
    its key, the repository, the number, the task, its session and the head. No statement for none."""
    if not taken:
        return []
    named = {
        "now": now,
        "wgs": [item.wg_id for item, _scope in taken],
        "epochs": [item.epoch for item, _scope in taken],
        "tags": [item.tag for item, _scope in taken],
        "tasks": [scope.task_id for _item, scope in taken],
        "sessions": [scope.session_id for _item, scope in taken],
        "keys": [item.conflict_key for item, _scope in taken],
        "ats": [item.reminded for item, _scope in taken],
        "heads": [item.head for item, _scope in taken],
    }
    return connection.execute(_reminded_sql(), named).fetchall()


LIMITS_MAX = 100
"""The conflicts one pass of `limits_due` names at most (the rest in the next pass)."""
UNTAKEN_AFTER = 2 * REPEAT_AFTER
"""How long after the last prompt of a conflict a reminder that no session took is shown to a person: due for as long as
it waited to become due (`reminders_used_up`)."""


@cache
def _untaken_sql() -> str:
    """The SQL condition that the reminder of the conflict `w` of the task `t` was due since `UNTAKEN_AFTER` and no
    session took it, although it could be handed all that time: the newest main session rests, no person stopped or
    interrupted it, nothing of the task works and no turn of it ran since `%(since)s`. A resume without a turn is no
    work: one that fails is tried again in every round and would hide the standstill for good."""
    newest = NEWEST_MAIN.format(task="t.id")
    return (
        "(w.told_at <= %(untaken)s"
        " AND NOT EXISTS (SELECT 1 FROM hub.session a JOIN hub.session_transition n ON n.session_id = a.id"
        " WHERE a.task_id = t.id AND a.active_at > %(since)s AND n.received_at > %(since)s AND (n.state = 'working'"
        " OR (SELECT b.state FROM hub.session_transition b WHERE b.session_id = n.session_id AND b.seq < n.seq"
        " ORDER BY b.seq DESC LIMIT 1) = 'working'))"
        " AND (SELECT 1 FROM hub.session r WHERE r.task_id = t.id AND r.state = ANY(%(running)s) LIMIT 1) IS NULL"
        " AND (SELECT 1 FROM hub.operation c WHERE c.task_id = t.id AND c.state = ANY(%(pending)s) LIMIT 1) IS NULL"
        f" AND (SELECT m.state = ANY(%(resting)s) AND NOT (h.stopped OR h.interrupted) FROM ({newest}) m"
        " CROSS JOIN LATERAL (" + failover.HELD_SQL.replace("%s", "m.id") + ") h(stopped, interrupted)))"
    )


@cache
def _limits_sql(*, named: bool) -> str:
    """The conflicts whose standstill is to be recorded (`reminders_used_up`), each with its task: by the partial index
    `pr_link_watch_reminded`, or by their keys those of the links `named`."""
    links = (
        "unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) k(wg, epoch, tag) JOIN hub.pr_link_watch w"
        " ON w.wg_id = k.wg AND w.epoch = k.epoch AND w.tag = k.tag"
    )
    return (
        f"SELECT w.wg_id, w.epoch, w.tag, s.task_id FROM {links if named else 'hub.pr_link_watch w'}"
        " JOIN hub.session s ON s.id = w.told_session_id JOIN hub.task t ON t.id = s.task_id AND t.state = 'idle'"
        " JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag AND l.outcome IS NULL"
        " WHERE w.remind_limit_at IS NULL AND w.repo_id IS NULL AND w.state = 'conflict' AND w.told_at IS NOT NULL"
        " AND w.told_key = w.conflict_key AND w.told_at <= %(since)s"
        f" AND CASE WHEN {used_up('w.reminders', 'w.reminders_total')} THEN true ELSE {_untaken_sql()} END"
        f" AND NOT {_person_since('s.task_id', 'w.told_at')}"
        ' ORDER BY w.wg_id, w.epoch, w.tag COLLATE "C" LIMIT %(most)s'
    )


@cache
def _used_up_sql() -> str:
    """Record the conflicts of `reminders_used_up`; a row another writer holds is left to the next pass."""
    return (
        f"WITH due AS ({_limits_sql(named=True)} FOR UPDATE OF w SKIP LOCKED)"
        " UPDATE hub.pr_link_watch w SET remind_limit_at = %(now)s, remind_limit_task = d.task_id FROM due d"
        " WHERE w.wg_id = d.wg_id AND w.epoch = d.epoch AND w.tag = d.tag RETURNING d.task_id"
    )


def _limits(now: datetime, most: int) -> dict[str, Any]:
    """The parameters of `_limits_sql`."""
    from agent_hub.tasks.completion import RUNNING  # noqa: PLC0415 - the tasks area imports this one

    return {
        "since": now - REPEAT_AFTER,
        "untaken": now - UNTAKEN_AFTER,
        "running": list(RUNNING),
        "pending": list(PENDING_OPERATIONS),
        "resting": list(RESTING),
        "most": most,
    }


def limits_due(connection: Connection, *, now: datetime) -> dict[UUID, list[tuple[UUID, int, str]]]:
    """The links `reminders_used_up` would record now, by their task, read without a lock: what the job
    `contexts.pr_watch_untold` records task by task, where no device reports."""
    found: dict[UUID, list[tuple[UUID, int, str]]] = {}
    for wg_id, epoch, tag, task_id in connection.execute(_limits_sql(named=False), _limits(now, LIMITS_MAX)).fetchall():
        found.setdefault(task_id, []).append((wg_id, epoch, tag))
    return found


def reminders_used_up(
    connection: Connection, *, now: datetime, links: Sequence[tuple[UUID | str, int, str]]
) -> list[UUID]:
    """The idle tasks of which a conflict outside the core repositories among the `links` `(wg, epoch, tag)` still
    stands `REPEAT_AFTER` after the last of its reminders, or whose due reminder no session took (`_untaken_sql`; module
    docstring, "A conflict that stands still"), recorded once. The caller derives their attention records anew in the
    same transaction, so a record of the limit is never without them: a report (`_standstills`) and the job
    `contexts.pr_watch_untold`. A reminder a session takes later ends the record (`_reminded_sql`)."""
    if not links:
        return []
    named = {**_limits(now, len(links)), **_keys_of(links), "now": now}
    return list(dict.fromkeys(row[0] for row in connection.execute(_used_up_sql(), named).fetchall()))


def _keys_of(links: Sequence[Sequence[Any]]) -> dict[str, Any]:
    """The arrays `wgs`, `epochs` and `tags` of the links, whose first three columns are their key."""
    return {name: [link[place] for link in links] for place, name in enumerate(("wgs", "epochs", "tags"))}


def _reminders(connection: Connection, rows: Sequence[tuple[Any, ...]], now: datetime) -> dict[tuple[Any, ...], str]:
    """`remind` of the assignment's rows that are due, by `(wg, epoch, tag)` (module docstring, "A conflict that stands
    still"): the time of the conflict's last prompt. The conflicts of a task are due together, once the oldest of them
    is and the task's last reminder is `REPEAT_AFTER` ago (`_CLOCKS`), and one prompt names at most `REMIND_NAMED` of
    them, also those of core repositories ("One reminder for a task"). Without a told conflict of a resting session
    outside the core repositories this reads nothing."""
    from agent_hub.tasks.completion import RUNNING  # noqa: PLC0415 - the tasks area imports this one

    told = [
        row for row in rows if row[14] and row[8] in RESTING and row[9] == "conflict" and row[10] and row[10] == row[12]
    ]
    standing = [row for row in told if not row[16]]
    if not standing:
        return {}
    parameters = {
        **_keys_of(standing),
        "tasks": [row[4] for row in standing],
        "mains": [row[7] for row in standing],
        "running": list(RUNNING),
        "pending": list(PENDING_OPERATIONS),
    }
    named: dict[UUID, list[tuple[Any, ...]]] = {}
    for found in connection.execute(_standing_sql(), parameters).fetchall():
        named.setdefault(found[3], []).append(found)
    beside = [row for row in told if row[16] and row[4] in named]
    if beside:
        asked = {**_keys_of(beside), "tasks": [row[4] for row in beside], "app": f"{display.app()[1]}[bot]"}
        for found in connection.execute(_core_standing_sql(), asked).fetchall():
            named[found[3]].append(found)
    recent = now - REPEAT_AFTER
    due = [task for task, conflicts in named.items() if min(one[4] for one in conflicts) <= recent]
    if due:
        due = [row[0] for row in connection.execute(_CLOCKS, {"tasks": due, "recent": recent}).fetchall()]
    return {
        tuple(found[:3]): format_time(found[4])
        for task in due
        for found in sorted(named[task], key=lambda one: (one[4], str(one[0]), one[1], one[2]))[:REMIND_NAMED]
    }


_CORE_REPOS = (
    "SELECT full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND full_name IS NOT NULL"
    " AND coordinated ORDER BY full_name"
)
"""The core repositories whose pull request a device names in its report (`core_repos`): the coordinated core
repositories of `GET /v1/device/core-repos` (`agent_hub.pulls.tasks.device_list`), without the installation's other
repositories that list also names (ADR-1316 D-2)."""


def assigned(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    now: datetime,
    switches: Switches | None = None,
    core_org: str | None = None,
) -> dict[str, Any]:
    """`{items, notices, core_repos}` of `GET /v1/device/pr-watch` (module docstring, "Assignment"); the item of a
    candidate for auto-merge carries `auto_merge` (`agent_hub.automerge.store.assignments`, ADR-695 section 10 point 2);
    every item carries `tell` (`_tell`, module docstring, "Bound"), one whose conflict stands still `remind`
    (`_reminders`; the answer then has `remind_text`), one whose conflict the hub's own prompt told `guarded`
    (`_guarded`), and `auto_fix {open, fixing}` while auto-fix is on
    (`switches`, module docstring "Auto-fix"). Every item carries `core` (its workgroup belongs to the core organization
    `core_org`) and, while the hub's reader keeps the link's pull request, `pull` with the hub's state of it
    (`_pull_state`); a kept pull request the hub's records do not tie to the watching task gets none, so the device
    reports it `checking` and reads it nowhere, and the hub names it `untied` past the bound (`_reason`); `core_repos`
    lists the core repositories a device names a pull request of (module docstring, "The state from the hub's
    reader")."""
    pairs = view.assigned()
    wgs = [UUID(wg) for _org, wg in pairs]
    core_wgs = {str(wg) for org, wg in pairs if core_org is not None and str(org) == core_org}
    covered = switches is not None and switches.enabled(PR_OUTCOMES_BOOK)
    rounds = covered or (switches is not None and switches.enabled(ROUNDS_FROM_HUB))
    parameters = {"wgs": wgs, "device": device, "max": ASSIGNED_MAX}
    rows = connection.execute(_ASSIGNED_ENDS if rounds else _ASSIGNED, parameters).fetchall()
    candidates = automerge.assignments(connection, ((str(row[0]), row[1], row[2]) for row in rows))
    items = [
        {
            "wg_id": str(row[0]),
            "epoch": row[1],
            "tag": row[2],
            "sealed": row[3],
            "task_id": str(row[4]),
            "origin": f"device:{row[5]}" if row[5] is not None else f"user:{row[6]}",
            "session_id": str(row[7]),
            "session_state": row[8],
            "state": row[9],
            "told_key": row[10],
            "checked_at": None if row[11] is None else format_time(row[11]),
            "tell": _tell(row, now),
            "core": str(row[0]) in core_wgs,
        }
        for row in rows
    ]
    reminders = _reminders(connection, rows, now)
    conflicts: list[Conflicting] = []
    for item, row in zip(items, rows, strict=True):
        pull = _pull_state(row, now=now if rounds else None, covered=covered)
        if pull is not None:
            item["pull"] = pull
            if pull["state"] == "conflict" and row[14]:
                conflicts.append((item["wg_id"], row[1], row[2], row[4], None if row[8] in ENDING else row[7], None))
        if tuple(row[:3]) in reminders:
            item["remind"] = reminders[tuple(row[:3])]
    guarded = _guarded(connection, conflicts, now)
    for item in items:
        if (item["wg_id"], item["epoch"], item["tag"]) in guarded:
            item["guarded"] = True
        candidate = candidates.get((item["wg_id"], item["epoch"], item["tag"]))
        if candidate is not None:
            item["auto_merge"] = candidate
    if autofix_on(switches):
        from agent_hub.autofix import store as autofix  # noqa: PLC0415 - auto-fix imports this module

        # the watching task of each link as the assignment read it (`_TASK`): auto-fix joins no link again
        fixing = autofix.fixing(connection, {(cast(UUID, row[0]), row[1], row[2]): cast(UUID, row[4]) for row in rows})
        for item in items:
            named = fixing[(UUID(item["wg_id"]), item["epoch"], item["tag"])]
            item["auto_fix"] = {"open": bool(named), "fixing": named}
    found = connection.execute(_NOTICES, (wgs, device, list(ENDING), NOTICES_MAX)).fetchall()
    notices = [
        {
            "wg_id": str(row[0]),
            "epoch": row[1],
            "tag": row[2],
            "task_id": str(row[3]),
            "conflict_key": row[4],
            "sealed": row[5],
            "session_id": str(row[6]),
        }
        for row in found
    ]
    core_repos: list[str] = []
    if core_wgs:  # one statement per read, never one per link, and none for a device outside the core organization
        core_repos = [str(row[0]) for row in connection.execute(_CORE_REPOS, (core_org,)).fetchall()]
    answer: dict[str, Any] = {"items": items, "notices": notices, "core_repos": core_repos}
    if core_repos:  # a report may name the head of a pull request it names (`Item.head`); an older hub refuses it
        answer["pull_heads"] = True
    if reminders:
        answer["remind_text"] = REMIND_TEXT
    return answer


def _watch(connection: Connection, item: Item, task_id: UUID, now: datetime, named: Named) -> str | None:
    """Store the state of the item; the conflict key a session of the watching task `task_id` was told of (None: none,
    also a key a session of another task took, `_TOLD`). `checking` is pending data (GitHub has not computed the
    state, a merge has not been confirmed yet, or the device could not read the link this round): it only renews
    `polled_at` (the assignment order) and the device's `reason` of a stored state and changes nothing else - a kept
    conflict, its start, its notice and the time it was read (`checked_at`) stay. A first report of a link creates its
    row, also a `checking` one (state `checking`, both times that report's: the link enters the assignment order; `pr
    list` reads a kept `checking` fresh). `conflict_at` is the time the conflict became untold: its first report, or
    the first report of a newer key once a session of the watching task was told of the key it replaces; a newer key of
    a conflict nobody was told of keeps it (a reset per key would defer `tell` and `untold` with every push to the
    head). `conflict_since` spans every key; a kept `conflict_at` is read as `_CONFLICT_AT`. Only a state that settles
    it (`clean`, `merged`, `closed`) drops the waiting notice, and `clean` also forgets what was told (`_FORGET`): the
    next conflict is a new one, also on the same head. The pull
    request the item names (`named`, `_named`) is kept by the same write as in a report's batch (`_UPSERT`, `_POLLED`:
    the statements of `_watch_all` for one link), no statement of its own."""
    previous = connection.execute(
        "SELECT w.state, w.conflict_key, w.conflict_since, CASE WHEN s.task_id = %s THEN w.told_key END,"
        f" {_CONFLICT_AT} FROM hub.pr_link_watch w"
        " LEFT JOIN hub.session s ON s.id = w.told_session_id"
        " WHERE w.wg_id = %s AND w.epoch = %s AND w.tag = %s FOR UPDATE OF w",
        (task_id, item.wg_id, item.epoch, item.tag),
    ).fetchone()
    written = _written(item, previous, now)
    if written.polled:
        _polled(connection, item, now, named)
    else:
        _upsert(connection, _UPSERT, [item], [written.row], named)
    if written.drops:
        _drop_notice(connection, item)
    return written.told_key


_STANDS = (
    "CASE WHEN w.repo_id IS NULL AND w.remind_limit_at IS NULL THEN w.told_at END,"
    f" {used_up('w.reminders', 'w.reminders_total')},"
    " CASE WHEN w.remind_limit_at IS NOT NULL AND w.state = 'conflict' THEN w.remind_limit_task END"
)
"""`Stored.told_at`, `Stored.spent` and `Stored.shown` of a watch row `w`."""
_WATCH_MANY = (
    "SELECT w.wg_id, w.epoch, w.tag, w.state, w.conflict_key, w.conflict_since,"
    f" CASE WHEN s.task_id = k.task THEN w.told_key END, {_CONFLICT_AT}, w.checked_at, {_STANDS}"
    " FROM unnest(%s::uuid[], %s::int[], %s::text[], %s::uuid[]) k(wg, epoch, tag, task)"
    " JOIN hub.pr_link_watch w ON w.wg_id = k.wg AND w.epoch = k.epoch AND w.tag = k.tag"
    " LEFT JOIN hub.session s ON s.id = w.told_session_id"
    ' ORDER BY w.wg_id, w.epoch, w.tag COLLATE "C" FOR UPDATE OF w'
)
"""The watch rows `_watch` locks and reads, of several links in one statement, locked in the order of their keys
(`_watch_all`), with `checked_at` for `_shown_anew` and the three columns of `_STANDS`."""
_CORE_PULL = (
    " LEFT JOIN hub.core_repo cr ON cr.org_id = k.org AND cr.full_name = k.repo AND cr.unlisted_at IS NULL"
    " AND cr.coordinated"
)
"""The core repository of the pull request an item names (`Item.pull`, `k.org` the core organization or null, `k.repo`
in lower case): a name of no listed coordinated core repository of the link's organization joins none and is not kept
(module docstring, "The state from the hub's reader")."""
_RETIED = (
    " RETURNING {row}.wg_id::text, {row}.epoch, {row}.tag, {row}.repo_id IS NOT NULL AND NOT EXISTS (SELECT 1"
    " FROM hub.pr_link_watch o WHERE o.wg_id = {row}.wg_id AND o.epoch = {row}.epoch AND o.tag = {row}.tag"
    " AND o.repo_id = {row}.repo_id AND o.number = {row}.number)"
)
"""The written rows, each with whether it names another pull request than before the statement, whose snapshot the
sub-select reads (`Named.moved`)."""
_POLLED_MANY = (
    "UPDATE hub.pr_link_watch w SET polled_at = %s, reason = k.reason, repo_id = COALESCE(cr.id, w.repo_id),"
    " number = CASE WHEN cr.id IS NULL THEN w.number ELSE k.number END"
    " FROM unnest(%s::uuid[], %s::int[], %s::text[], %s::text[], %s::uuid[], %s::text[], %s::int[])"
    f" k(wg, epoch, tag, reason, org, repo, number){_CORE_PULL}"
    " WHERE w.wg_id = k.wg AND w.epoch = k.epoch AND w.tag = k.tag" + _RETIED.format(row="w")
)
"""`_polled` of several links in one statement, keeping the pull request an item names (`_CORE_PULL`; none named: the
kept one stays)."""
_FORGET = ", ".join(
    f"{column} = CASE WHEN EXCLUDED.state = 'clean' THEN {none} ELSE hub.pr_link_watch.{column} END"
    for column, none in (
        ("told_key", "NULL"),
        ("told_at", "NULL"),
        ("told_session_id", "NULL"),
        ("told_head", "NULL"),
        ("reminders", "0"),
        ("reminders_total", "0"),
        ("remind_limit_at", "NULL"),
    )
)
"""A report that reads `clean` ends the conflict, so what was told of it is forgotten (module docstring, "Once per
conflict") with the count of its reminders; every other state keeps it."""
_CLEAN_AT = (
    "clean_at = CASE WHEN EXCLUDED.state = 'clean' THEN hub.pr_link_watch.polled_at ELSE hub.pr_link_watch.clean_at END"
)
"""From when the newest clean read of the link counts (`_guarded_sql`): the time of the report before it. A device
reports each link once per assignment, so that report is older than the assignment this one answers, and a prompt the
hub ordered since belongs to a conflict the device did not see yet. An older runner needs nothing for it. A link's
first report has none before it and sets no time."""
_UPSERT_MANY = (
    "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since,"
    " conflict_at, reason, repo_id, number) SELECT k.wg, k.epoch, k.tag, k.state, k.conflict_key,"
    " k.checked_at, k.polled_at, k.conflict_since, k.conflict_at, k.reason, cr.id,"
    " CASE WHEN cr.id IS NOT NULL THEN k.number END"
    " FROM unnest(%s::uuid[], %s::int[], %s::text[], %s::text[],"
    " %s::text[], %s::timestamptz[], %s::timestamptz[], %s::timestamptz[], %s::timestamptz[], %s::text[], %s::uuid[],"
    " %s::text[], %s::int[]) k(wg, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since,"
    f" conflict_at, reason, org, repo, number){_CORE_PULL}"
    ' ORDER BY k.wg, k.epoch, k.tag COLLATE "C" ON CONFLICT (wg_id, epoch, tag)'
    " DO UPDATE SET state = EXCLUDED.state, conflict_key = EXCLUDED.conflict_key,"
    " checked_at = GREATEST(EXCLUDED.checked_at, hub.pr_link_watch.checked_at),"
    " polled_at = EXCLUDED.polled_at, conflict_since = EXCLUDED.conflict_since, conflict_at = EXCLUDED.conflict_at,"
    f" {_FORGET}, {_CLEAN_AT},"
    " reason = EXCLUDED.reason, repo_id = COALESCE(EXCLUDED.repo_id, hub.pr_link_watch.repo_id),"
    " number = CASE WHEN EXCLUDED.repo_id IS NULL THEN hub.pr_link_watch.number"
    " ELSE EXCLUDED.number END" + _RETIED.format(row="hub.pr_link_watch")
)
"""`_UPSERT` of several links in one statement, in the order of their keys, keeping the pull request an item names
(`_CORE_PULL`; none named: the kept one stays); a key occurs at most once (`report` takes a link named twice item by
item). A stored `checked_at` later than the report's own stays (module docstring: the time never moves back)."""
_DROP_MANY = (
    "DELETE FROM hub.pr_link_notice n USING unnest(%s::uuid[], %s::int[], %s::text[]) k(wg, epoch, tag)"
    " WHERE n.wg_id = k.wg AND n.epoch = k.epoch AND n.tag = k.tag"
)
"""`_drop_notice` of several links in one statement."""


@dataclass(frozen=True)
class Stored:
    """What the batch of a report (`_watch_all`) stored of an item of an open task, for the rest of `_one`: the watch
    row before as `_one` reads it (`conflict_key, state, checked_at`, None without one), the conflict key a session of
    the watching task was told of, and whether the item changed the stored text (`_text`)."""

    previous: tuple[Any, ...] | None
    told_key: str | None
    texted: bool
    told_at: datetime | None = None
    """When the conflict had its last prompt, None without one, in a core repository or once its standstill is recorded
    (`_standstills`, as the next two)."""
    spent: bool = False
    """Its reminders are used up."""
    shown: UUID | None = None
    """The task whose attention record shows its standstill, None while none does."""


class Named(dict[tuple[str, int, str], tuple[str, str, int]]):
    """Link key -> (the core organization, `owner/name` in lower case, number) of an item that names its pull request
    and whose link belongs to the core organization (`_named`). `moved` gets the links whose watch row names another
    pull request since (`_RETIED`): what their rows show of its links' `off` follows from it."""

    def __init__(self, moved: list[tuple[str, int, str]] | None = None) -> None:
        super().__init__()
        self.moved: list[tuple[str, int, str]] = [] if moved is None else moved

    def note(self, rows: list[Any]) -> None:
        self.moved += [(str(row[0]), int(row[1]), str(row[2])) for row in rows if row[3]]


def _named(item: Item, org_id: UUID, core_org: str | None) -> tuple[str, str, int] | None:
    """What a report keeps of the pull request an item names (`Item.pull`): only for a link of the core organization
    (module docstring, "The state from the hub's reader"); the repository is matched against the listed coordinated
    core repositories in the statement that keeps it (`_CORE_PULL`)."""
    if item.pull is None or core_org is None or str(org_id) != core_org:
        return None
    return core_org, item.pull[0].lower(), item.pull[1]


def _pull_arrays(items: list[Item], named: Named) -> tuple[list[str | None], list[str | None], list[int | None]]:
    """The arrays `org, repo, number` of `_POLLED_MANY` and `_UPSERT_MANY` for `items`, null where an item names
    nothing to keep."""
    found = [named.get((item.wg_id, item.epoch, item.tag)) for item in items]
    return (
        [None if entry is None else entry[0] for entry in found],
        [None if entry is None else entry[1] for entry in found],
        [None if entry is None else entry[2] for entry in found],
    )


def _poll(connection: Connection, statement: str, items: list[Item], now: datetime, named: Named) -> None:
    """`statement` (`_POLLED_MANY`, or `_POLLED` for one link) for `items`: `polled_at` and the reason renewed, and the
    pull request an item names kept (`_CORE_PULL`)."""
    written = connection.execute(
        statement,
        (
            now,
            [item.wg_id for item in items],
            [item.epoch for item in items],
            [item.tag for item in items],
            [item.reason for item in items],
            *_pull_arrays(items, named),
        ),
    )
    named.note(written.fetchall())


def _upsert(
    connection: Connection, statement: str, items: list[Item], rows: list[tuple[Any, ...]], named: Named
) -> None:
    """`statement` (`_UPSERT_MANY`, or `_UPSERT` for one link) for `items` and their `_Written.row`s: the states
    stored, and the pull request an item names kept (`_CORE_PULL`)."""
    columns = [list(column) for column in zip(*rows, strict=True)]
    named.note(connection.execute(statement, (*columns, *_pull_arrays(items, named))).fetchall())


def _watch_all(
    connection: Connection, open_items: list[tuple[Item, UUID]], now: datetime, named: Named | None = None
) -> dict[tuple[str, int, str], Stored]:
    """`_watch` and `_text` of several items of open tasks (each item with its watching task, each link once) in at
    most four statements and one per item with a text: their watch rows locked and read in the order of their keys
    (`_WATCH_MANY`), then the renewals of `checking` (`_POLLED_MANY`), the stored states (`_UPSERT_MANY`) and the
    dropped notices (`_DROP_MANY`), each decided by `_written` as the item-by-item `_watch` decides it. Read item by
    item, the two reads of a watch row and its write were three round trips per link (ADR-1191). The pull request an
    item names (`named`) is kept by the same two writes, no statement of its own."""
    if not open_items:
        return {}
    named = Named() if named is None else named
    keys = [(item.wg_id, item.epoch, item.tag) for item, _task in open_items]
    rows = connection.execute(
        _WATCH_MANY,
        (
            [key[0] for key in keys],
            [key[1] for key in keys],
            [key[2] for key in keys],
            [task for _item, task in open_items],
        ),
    ).fetchall()
    found = {(str(row[0]), int(row[1]), str(row[2])): tuple(row[3:]) for row in rows}
    polled: list[Item] = []
    upserted: list[Item] = []
    upserts: list[tuple[Any, ...]] = []
    drops: list[Item] = []
    told: dict[tuple[str, int, str], str | None] = {}
    for item, _task in open_items:
        key = (item.wg_id, item.epoch, item.tag)
        row = found.get(key)
        written = _written(item, None if row is None else row[:5], now)
        told[key] = written.told_key
        if written.polled:
            polled.append(item)
        else:
            upserted.append(item)
            upserts.append(written.row)
        if written.drops:
            drops.append(item)
    if polled:
        _poll(connection, _POLLED_MANY, polled, now, named)
    if upserts:
        _upsert(connection, _UPSERT_MANY, upserted, upserts, named)
    if drops:
        connection.execute(
            _DROP_MANY, ([item.wg_id for item in drops], [item.epoch for item in drops], [item.tag for item in drops])
        )
    stored: dict[tuple[str, int, str], Stored] = {}
    for item, _task in open_items:
        key = (item.wg_id, item.epoch, item.tag)
        row = found.get(key)
        previous = None if row is None else (row[1], row[0], row[5])
        reminders = () if row is None else row[6:9]
        stored[key] = Stored(previous, told[key], _text(connection, item, now), *reminders)
    return stored


_UPSERT = _UPSERT_MANY
"""The state a report stores of a link item by item (`_watch`, `_Written.row`): the batch's statement for one link, so
the item-by-item way keeps a named pull request by the same rule (`_CORE_PULL`)."""
_POLLED = _POLLED_MANY
"""`_polled` of a link item by item: the batch's statement for one link."""


@dataclass(frozen=True)
class _Written:
    """What `_watch` stores of an item, decided from the link's locked watch row before (`_written`): only `polled_at`
    and the reason renewed (`polled`) or the row `row` of `_UPSERT`; whether a waiting notice is dropped (`drops`);
    the conflict key a session of the watching task was told of (`told_key`)."""

    polled: bool
    row: tuple[Any, ...]
    drops: bool
    told_key: str | None


def _written(item: Item, previous: tuple[Any, ...] | None, now: datetime) -> _Written:
    """`_watch`'s decision from the link's watch row as it locked it (`state, conflict_key, conflict_since, told_key
    of the watching task, conflict_at`, None without a row): the one rule of the per-item `_watch` and of a report's
    batch (`_watch_all`)."""
    drops = item.state in ("clean", *ENDED_STATES)
    told = None if previous is None or item.state == "clean" else cast(str | None, previous[3])
    if item.state == "checking" and previous is not None:
        return _Written(True, (), drops, told)
    conflict = item.state == "conflict"
    since = at = None
    if conflict:
        kept = previous if previous is not None and previous[0] == "conflict" else None
        since = now if kept is None else kept[2]
        # the time a conflict nobody was told of counts from: a newer key (the head moved) keeps it, unless a session
        # of the watching task was told of the key it replaces (`kept[3]`, `_TOLD`); else every push would reset it
        carried = kept is not None and (kept[1] == item.conflict_key or kept[3] != kept[1])
        at = cast(tuple[Any, ...], kept)[4] if carried else now
    row = (
        item.wg_id,
        item.epoch,
        item.tag,
        item.state,
        item.conflict_key if conflict else None,
        now,
        now,
        since,
        at,
        item.reason if item.state in ("conflict", "checking") else None,
    )
    return _Written(False, row, drops, told)


def _text(connection: Connection, item: Item, now: datetime) -> bool:
    """Keep the device's judgement of the pull request's title and text (`Item.text`, module docstring "Pull request
    text") on the link's watch row, which `_watch` wrote; True when the codes changed (the live frame shows them). A
    report that did not judge them (None) keeps the stored judgement and its time. The mark the device judged them
    under (`Item.text_mark`, module docstring "The state from the hub's reader") is kept in the same statement, also
    for a repository that states no rule (no codes then); a judgement without one clears it, so the next assignment
    asks for the text again."""
    if item.text is None and item.text_mark is None:
        return False
    codes = None if item.text is None else sorted(set(item.text), key=TEXT_CODES.index)
    found = connection.execute(
        "WITH old AS (SELECT text_codes FROM hub.pr_link_watch WHERE wg_id = %s AND epoch = %s AND tag = %s)"
        " UPDATE hub.pr_link_watch SET text_codes = COALESCE(%s::text[], text_codes),"
        " text_at = CASE WHEN %s THEN %s::timestamptz ELSE text_at END, text_mark = %s::text"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s RETURNING (SELECT text_codes FROM old)",
        (
            item.wg_id,
            item.epoch,
            item.tag,
            codes,
            codes is not None,
            now,
            item.text_mark,
            item.wg_id,
            item.epoch,
            item.tag,
        ),
    ).fetchone()
    return codes is not None and found is not None and found[0] != codes


def _polled(connection: Connection, item: Item, now: datetime, named: Named) -> None:
    """Renew only `polled_at` (the assignment order) and the device's `reason` of the link's stored state, and keep the
    pull request the item names (`named`, `_CORE_PULL`); nothing else of it changes, and a link without one stays
    without."""
    _poll(connection, _POLLED, [item], now, named)


def _drop_notice(connection: Connection, item: Item) -> None:
    connection.execute(
        "DELETE FROM hub.pr_link_notice WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (item.wg_id, item.epoch, item.tag),
    )


@cache
def _told_sql() -> str:
    """A conflict told for the first time: the reminders of its head begin anew, and those over all heads where a person
    wrote since the last prompt (read only for a link that was reminded). `told_head` keeps the head it was told of, for
    a pull request of a core repository: the one the report names (`Item.head`), else the one the hub knows now."""
    fresh = _person_since("%(task)s", "told_at")
    return (
        "UPDATE hub.pr_link_watch SET told_key = %(key)s, told_at = %(at)s, told_session_id = %(session)s,"
        " told_head = COALESCE(%(head)s::text, (SELECT p.head_sha FROM hub.core_pull p"
        " WHERE p.repo_id = pr_link_watch.repo_id AND p.number = pr_link_watch.number)),"
        " reminders = 0, remind_limit_at = NULL,"
        f" reminders_total = CASE WHEN reminders_total = 0 OR {fresh} THEN 0 ELSE reminders_total END"
        " WHERE wg_id = %(wg)s AND epoch = %(epoch)s AND tag = %(tag)s"
    )


def _told(connection: Connection, item: Item, task_id: UUID, session: str, now: datetime) -> None:
    """The session of the watching task was told of the link's current conflict `item.conflict_key`: a waiting notice of
    the link is done, also one of an older conflict (the told session knows the current one)."""
    named = {"key": item.conflict_key, "at": item.told_at or now, "session": session, "task": task_id}
    place = {"wg": item.wg_id, "epoch": item.epoch, "tag": item.tag, "head": item.head}
    connection.execute(_told_sql(), {**named, **place})
    _drop_notice(connection, item)


def forget_task(connection: Connection, wg_id: UUID | str, epoch: int, tag: str) -> None:
    """A link moved to another task (a device's link replaced a person's, `store.link_pr`): the conflict a session of
    the old task was told of and the notice kept for it do not belong to the new task; the stored merge state stays."""
    connection.execute(
        "UPDATE hub.pr_link_watch SET told_key = NULL, told_at = NULL, told_session_id = NULL, told_head = NULL,"
        " reminders = 0, reminders_total = 0, remind_limit_at = NULL"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (wg_id, epoch, tag),
    )
    connection.execute(
        "DELETE FROM hub.pr_link_notice WHERE wg_id = %s AND epoch = %s AND tag = %s", (wg_id, epoch, tag)
    )


_KEEP_NOTICE = (
    " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET"
    " task_id = EXCLUDED.task_id, conflict_key = EXCLUDED.conflict_key, sealed = EXCLUDED.sealed,"
    " created_at = EXCLUDED.created_at"
    " WHERE hub.pr_link_notice.conflict_key <> EXCLUDED.conflict_key"
    " OR hub.pr_link_notice.task_id <> EXCLUDED.task_id"
)
"""The rule of a kept notice (`_keep_notice`, `_keep_notices`): a link's notice replaces the one kept for it only for
another conflict or another task."""


def _keep_notice(connection: Connection, item: Item, task_id: UUID, now: datetime) -> None:
    connection.execute(
        "INSERT INTO hub.pr_link_notice (wg_id, epoch, tag, task_id, conflict_key, sealed, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)" + _KEEP_NOTICE,
        (item.wg_id, item.epoch, item.tag, task_id, item.conflict_key, item.notice, now),
    )


def _keep_notices(connection: Connection, kept: Sequence[tuple[Item, UUID]], now: datetime) -> None:
    """`_keep_notice` of every `(item, task)` of `kept` in one statement (each link once: the report's batch holds no
    link twice), by the same rule (`_KEEP_NOTICE`)."""
    if not kept:
        return
    connection.execute(
        "INSERT INTO hub.pr_link_notice (wg_id, epoch, tag, task_id, conflict_key, sealed, created_at)"
        " SELECT k.wg_id, k.epoch, k.tag, k.task_id, k.conflict_key, k.sealed, %s FROM unnest(%s::uuid[], %s::int[],"
        " %s::text[], %s::uuid[], %s::text[], %s::text[]) k(wg_id, epoch, tag, task_id, conflict_key, sealed)"
        + _KEEP_NOTICE,
        (
            now,
            [item.wg_id for item, _task in kept],
            [item.epoch for item, _task in kept],
            [item.tag for item, _task in kept],
            [task_id for _item, task_id in kept],
            [item.conflict_key for item, _task in kept],
            [item.notice for item, _task in kept],
        ),
    )


def _task_free(connection: Connection, task_id: UUID, *, write: bool, audit_tried: bool = False) -> bool:
    """Lock the task row without waiting - `write`: a writer's lock (`taskstate.ROW_LOCK`, `FOR NO KEY UPDATE`, the
    lock a start or another write needs), else `FOR KEY SHARE` (what a kept notice needs) -: False when another
    transaction holds a lock that conflicts. Never `FOR UPDATE`. The report holds the audit lock by then, so a holder of
    a conflicting lock can only be a job that only tried the audit lock (`lock_task(..., audit_tried=True)`), and the
    report never waits for it; the device reports the conflict again with its next tick. A writer's lock
    (`taskstate.ROW_LOCK`) and a key share do not conflict, so a kept notice never waits for a writer and a start never
    waits for an insert that names the task.

    The global audit lock comes before the row, only tried (`TRY_AUDIT_LOCK`; False while another transaction holds
    it): the one lock order of `agent_hub.sessions.taskstate`, so a caller that goes on to `lock_task` and its audit
    rows never waits for the audit lock while it holds the row - the report holds the lock already (`_lock`, taken again
    at once), and the jobs that only try the task (`agent_hub.openpulls.store.step`, `agent_hub.coordinator.store.wake`)
    leave it to their next pass, as for a held row. `audit_tried`: the caller tries the audit lock itself, later, and
    never waits for it (the sweep of `agent_hub.autofix.wake`, `lock_task(..., audit_tried=True)`)."""
    if not audit_tried and not cast(tuple[bool], connection.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,)).fetchone())[0]:
        return False
    strength = "NO KEY UPDATE" if write else "KEY SHARE"  # `ROW_LOCK` or a key share; `test_row_locks` keeps it so
    found = connection.execute(
        f"SELECT 1 FROM hub.task WHERE id = %s FOR {strength} SKIP LOCKED", (task_id,)
    ).fetchone()
    return found is not None


def _tasks_free(connection: Connection, task_ids: Sequence[UUID]) -> dict[UUID, bool]:
    """`_task_free` without `write` (a key share, what a kept notice needs) of every task of `task_ids` in one
    statement, by their primary keys in the order of their IDs: whether each is free (ADR-2431: the report's batch
    probed them one statement per item, a hundred for a report of a hundred notices)."""
    if not task_ids:
        return {}
    wanted = sorted(set(task_ids), key=str)
    free = {
        cast(UUID, row[0])
        for row in connection.execute(
            "SELECT id FROM hub.task WHERE id = ANY(%s::uuid[]) ORDER BY id FOR KEY SHARE SKIP LOCKED", (wanted,)
        ).fetchall()
    }
    return {task_id: task_id in free for task_id in wanted}


def _wake(
    connection: Connection, task_id: UUID, session: UUID, *, now: datetime, online_seconds: int, effects: Effects
) -> str:
    """`started` when a new main session of the task was started for the notice, `waits` otherwise (module docstring,
    "A conflict without a live session"); the task row is locked and the newest main session read again under it -
    only when no other writer holds it (`_task_free`), else the notice waits for the next report."""
    if not _task_free(connection, task_id, write=True):
        return "waits"
    task = cast(TaskRow, lock_task(connection, task_id))
    newest = connection.execute(NEWEST_MAIN.format(task="%s"), (task_id,)).fetchone()
    if task.state == "closed" or newest is None or newest[0] != session or newest[1] not in ENDING:
        return "waits"
    stopped, _interrupted = failover.held(connection, session)
    return (
        "waits"
        if stopped or newest[1] == STOPPING or not _may_restart(connection, task, session, now)
        else _start(connection, task, now=now, online_seconds=online_seconds, effects=effects, later=True)
    )


_RESTART_FACTS = (
    "SELECT s.state, s.state_reason, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id"
    " AND t.seq = 1), EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = s.task_id AND a.action = 'task.close'"
    " AND a.at >= s.created_at) FROM hub.session s WHERE s.id = %s"
)
"""The facts `_may_restart` decides on: the session's state and reason, the reason of its first transition, and
whether the task was closed after the session started - read through the partial index `audit_task_rare` (migration
`20261219184500_audit_task_rare`, the action a literal), so a task with a long history is not walked row by row
(production 2026-12-19: 37 executions over 100 ms, at most 989.6 ms, while it walked `audit_task`)."""
_WATCH_STARTED = (WAKE_REASON, prompts.CONFLICT_FIX_REASON, prompts.OPEN_PULL_REASON, prompts.REPAIR_REASON)
"""The reasons of the first transition of a session this watch, auto-fix, the guard of open pull requests or the repair
of a red branch started: such a session is never followed by a start of this watch (`_may_restart`)."""
_START_FACTS = (
    "SELECT s.id, t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, s.state, s.state_reason,"
    " (SELECT r.reason FROM hub.session_transition r WHERE r.session_id = s.id AND r.seq = 1),"
    " EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = s.task_id AND a.action = 'task.close'"
    " AND a.at >= s.created_at), (SELECT 1 FROM hub.audit a WHERE a.session_id = s.id"
    " AND a.action = 'session.control' AND a.detail->>'action' = 'stop' LIMIT 1) IS NOT NULL,"
    " s.depth = 0 AND s.id = (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1),"
    " CASE WHEN s.state = 'failed' AND s.state_reason = ANY(%(access_causes)s) AND s.device_id IS NOT NULL THEN "
    + health.DEVICE_ACCESS.format(session="s")
    + " ELSE false END,"
    " CASE WHEN s.state = 'failed' AND s.state_reason = ANY(%(access_causes)s) THEN ARRAY(SELECT DISTINCT c.kind"
    " FROM hub.credential c WHERE c.owner_id = t.owner_id AND c.kind = ANY(%(model_kinds)s) AND <serves>) END,"
    " COALESCE(u.untold, false),"
    f" (SELECT true FROM hub.task f WHERE f.id = t.id {ROW_LOCK} SKIP LOCKED) IS NOT NULL,"
    " CASE WHEN s.state = 'failed' AND (s.state_reason = ANY(%(recovery_causes)s)"
    " OR s.state_reason = ANY(%(access_causes)s)) THEN <attempts> END,"
    " CASE WHEN s.state = 'failed' AND s.state_reason = ANY(%(access_causes)s) THEN <access> END"
    " FROM unnest(%(sessions)s::uuid[]) k(id) JOIN hub.session s ON s.id = k.id JOIN hub.task t ON t.id = s.task_id"
    " LEFT JOIN (SELECT u.session_id, bool_or((SELECT CASE WHEN ts.task_id = u.task_id THEN w.told_key END"
    " FROM hub.pr_link_watch w LEFT JOIN hub.session ts ON ts.id = w.told_session_id"
    " WHERE w.wg_id = u.wg AND w.epoch = u.epoch AND w.tag = u.tag) IS DISTINCT FROM u.conflict_key) AS untold"
    " FROM unnest(%(link_sessions)s::uuid[], %(link_tasks)s::uuid[], %(link_wgs)s::uuid[], %(link_epochs)s::int[],"
    " %(link_tags)s::text[], %(link_keys)s::text[]) u(session_id, task_id, wg, epoch, tag, conflict_key)"
    " GROUP BY u.session_id) u ON u.session_id = s.id"
)
"""The facts `_startable` decides on, of every candidate session of a report in one statement, each session by its
primary key: its task (the columns of `taskstate.TaskRow`), the session's state and reason, `_RESTART_FACTS` (the first
transition's reason, and the task's closing after the session started through `audit_task_rare`), a person's stop of
the session (`failover.HELD_SQL`'s first fact, through `audit_session_action` by the session), and the facts of HOT-51's
own decision (`recovery._applies`) that it reads per session: whether the session is the newest main session of its
task (`recovery._eligible`), whether its start got no model access because of its device (`health.DEVICE_ACCESS`, as
`health.device_access` reads it) and which model credentials the owner holds (`recovery._model_credential`,
`model_kinds.SERVES` in place of `<serves>`) - the last two only for a failure whose reason needs them (`CASE`). The
stop is a scalar subquery with `LIMIT 1` and the credentials an array of the owner's kinds, never `EXISTS`: the planner
may turn an `EXISTS` correlated by equality alone into a hashed subplan that reads every `session.control` row of the
index, or every model credential, once per statement (their generic plans did). Then the two facts `_conflict` decides
before it wakes a task: whether a reported
conflict of the session's task is untold - the key a session of the task was told of (`_TOLD`) differs from the
item's key; an item whose key was told is answered `told` - read once per reported link (each watch row by its
primary key in a scalar subquery) and aggregated per session (`u`, joined by the session), so the
read grows with the report's links, never with their product with the candidates - and whether the task
row is free for a writer's lock (`taskstate.ROW_LOCK` with `SKIP LOCKED`, which also holds the key share of `_task_free`
that keeping the notice takes). Last, what decides which credential serves a session without an access
(`model_kinds.FACTS`, in place of `<access>`), and before it HOT-51's count of attempts of the task
(`recovery.ATTEMPT_NUMBER_SQL`, the one expression of `recovery.attempt_number`, in place of `<attempts>`:
`start_facts`), only for a failure whose reason HOT-51 may answer (`CASE`), so a report reads one statement for all its
candidates instead of one more per such task (hint 3 of Review 1 at 8c3b007). `_startable` runs the statement in a
savepoint it rolls back, so the probe keeps no lock: the report takes its prompt and audit locks before any row
(`_lock`)."""


def start_facts() -> str:
    """`_START_FACTS` with HOT-51's count of attempts of each candidate's task (`recovery.ATTEMPT_NUMBER_SQL` over
    `t.id`) and the facts of its access (`model_kinds.FACTS`); composed on first use, as the sessions area imports this
    one (`contexts.store`)."""
    if "sql" not in _START_SQL:
        from agent_hub.sessions import model_kinds, recovery  # noqa: PLC0415 - recovery imports this area

        attempts = recovery.ATTEMPT_NUMBER_SQL.format(task="t.id")
        composed = _START_FACTS.replace("<attempts>", attempts).replace("<access>", model_kinds.FACTS)
        _START_SQL["sql"] = composed.replace("<serves>", model_kinds.SERVES)
    return _START_SQL["sql"]


_START_SQL: dict[str, str] = {}
"""The composed statement of `start_facts`, once per process."""


RestartFacts = tuple[str, str | None, str | None, bool]
"""`(state, state_reason, first reason, closed)` of a session, the facts of `_RESTART_FACTS`."""


def _restarts(
    connection: Connection,
    task: TaskRow,
    session: UUID,
    facts: RestartFacts,
    now: datetime,
    *,
    applies: Callable[[str | None], bool] | None = None,
    attempts: int | None = None,
) -> bool:
    """`_may_restart` on the facts of `_RESTART_FACTS` of the session (`state, state_reason, first reason, closed`):
    whether HOT-51 answers a failure is `recovery._applies`, or `applies` on facts the caller read already
    (`_startable`); a reason HOT-51 never answers reads nothing more (`recovery._applies` refuses a reason outside
    `recovery.CAUSES` and `health.ACCESS_CAUSES` whatever its own reads find), and only a failure HOT-51 answers reads
    HOT-51's count of attempts (`recovery.attempt_number`), or takes `attempts`, the same count the caller read already
    (`_startable`)."""
    from agent_hub.sessions import recovery  # noqa: PLC0415 - recovery imports this area (contexts.store)

    state, cause, first, closed = facts
    if first in _WATCH_STARTED or closed:
        # a session the watch started, or one the closing of the task ended (a reopened task waits for a person)
        return False
    if state != "failed":
        return True
    if cause not in recovery.CAUSES and cause not in health.ACCESS_CAUSES:
        return False
    found = recovery._applies(connection, task, session, cause, now) if applies is None else applies(cause)
    if not found:
        return False
    return (recovery.attempt_number(connection, task.id) if attempts is None else attempts) <= recovery.MAX_ATTEMPTS


class _Probed(Exception):
    """Leaves the savepoint of `_startable` after its read: the savepoint is rolled back, and with it the row locks of
    the probe of `_START_FACTS`."""


def _startable(
    connection: Connection, candidates: dict[UUID, UUID], noticed: Sequence[tuple[UUID, Item]], now: datetime
) -> list[UUID]:
    """The tasks of `candidates` (each task with its newest main session that ended, in the order of the report's
    items) the report may start, at most `STARTS_PER_REPORT`, the first in that order: the conditions of `_conflict`
    and `_wake` - an open task, a conflict of the task's items with a notice (`noticed`, each with its task's session)
    that no session of the task was told of, a task row no other transaction holds against a writer (`_task_free`), a
    session not `stopping`, no person's stop of it (`failover.held`) and `_may_restart` - decided before any lock of the
    report, so a task they refuse never takes a place of the bound (ADR-2431 decision 7). One statement for every
    candidate (`start_facts`, with the facts of HOT-51's decision, `recovery.applies_on`, and HOT-51's count of
    attempts, `recovery.ATTEMPT_NUMBER_SQL`), run in a savepoint that is rolled back after its read, so its probe of the
    task rows keeps no lock; a report reads the same few statements whatever its candidates and refusals - a few more
    only for each candidate that is a hosted orchestrator without an access (`model_kinds.pooled`), and for each owner
    whose task without an access has its program chosen again (`rechoice.takes`) -, and its one read is bounded by the
    report's items (`ITEMS_MAX`). Read without keeping a lock, as `_watched` reads the scope: `_conflict` and `_wake`
    decide every condition again under the report's locks, and a task whose facts changed in between waits for the next
    report."""
    from agent_hub.sessions import (  # noqa: PLC0415 - recovery imports this area (contexts.store)
        model_kinds,
        rechoice,
        recovery,
    )

    if not candidates:
        return []
    sessions_task = {session: task_id for task_id, session in candidates.items()}  # each task's newest main session
    params = {
        "sessions": list(candidates.values()),
        "access_causes": list(health.ACCESS_CAUSES),
        "device_refusals": list(health.DEVICE_REFUSALS),
        "refused_for": RUNNER_REFUSED_TIME,
        "model_kinds": list(model_kinds.MODEL_KINDS),
        "link_sessions": [session for session, _item in noticed],
        "link_tasks": [sessions_task[session] for session, _item in noticed],
        "link_wgs": [item.wg_id for _session, item in noticed],
        "link_epochs": [item.epoch for _session, item in noticed],
        "link_tags": [item.tag for _session, item in noticed],
        "link_keys": [item.conflict_key for _session, item in noticed],
        "recovery_causes": sorted(recovery.CAUSES),
        **recovery.ATTEMPT_PARAMS,
    }
    facts: dict[UUID, tuple[Any, ...]] = {}
    with suppress(_Probed), connection.transaction():  # a savepoint `_Probed` rolls back: the probe keeps no lock
        facts = {cast(UUID, row[0]): row for row in connection.execute(start_facts(), params).fetchall()}
        raise _Probed
    # a hosted orchestrator an organization serves runs on that organization's subscriptions, and on an own access only
    # where a device uses one of its kind
    asked = {session: row[18] for session, row in facts.items() if row[18] is not None}
    pool = model_kinds.pooled(connection, asked)
    own = {
        session: (TaskRow(*facts[session][1:7]), found, model_kinds.own_kinds(found, pool.get(session)))
        for session, found in asked.items()
    }
    kinds = rechoice.takes(connection, own, now)
    counted = {session for session, found in pool.items() if found.counts}
    # whose owner has no own access that serves the session, but a subscription released to the task's organization, as
    # `recovery._applies` counts it: read at once for the whole report
    released = model_kinds.released(
        connection,
        {
            session: model_kinds.Waiting(facts[session][2], facts[session][4], served)
            for session, served in kinds.items()
            if session not in counted and served.isdisjoint(facts[session][14])
        },
    )
    counted |= released
    chosen: list[UUID] = []
    for task_id, session in candidates.items():
        row = facts.get(session)
        if row is None or row[5] == "closed" or row[7] == STOPPING or row[11] or not row[15] or not row[16]:
            continue
        task = TaskRow(row[1], row[2], row[3], row[4], row[5], row[6])

        def applies(cause: str | None, row: tuple[Any, ...] = row, session: UUID = session) -> bool:
            # `recovery._applies` on the facts read above: the task is open (checked), the session the newest
            return bool(row[12]) and recovery.applies_on(
                cause,
                device=lambda: bool(row[13]),
                credential=lambda: session in counted or not kinds[session].isdisjoint(row[14]),
            )

        attempts = None if row[17] is None else int(row[17])
        facts_of = (row[7], row[8], row[9], bool(row[10]))
        if _restarts(connection, task, session, facts_of, now, applies=applies, attempts=attempts):
            chosen.append(task_id)
            if len(chosen) == STARTS_PER_REPORT:
                break
    return chosen


def _may_restart(connection: Connection, task: TaskRow, session: UUID, now: datetime) -> bool:
    """The limits of the platform's own restarts (HOT-51, `agent_hub.sessions.recovery`), decided as HOT-51 decides
    them: a session that failed is started again only for a failure HOT-51 answers with its own attempt
    (`recovery._applies`: a reason of `recovery.CAUSES`, a missing model access only while the owner holds a credential
    that serves the session, `agent_hub.sessions.model_kinds`, or a start without a model access because of its
    device) and only while HOT-51 has not given up on the task (`recovery.attempt_number` within
    `recovery.MAX_ATTEMPTS`: an exhausted task stays `failed` for a person's "Retry") - never for a credit, budget,
    runtime, quota or refusal stop a person must change; a session the closing of its task ended (audit `task.close`
    after the session started) is never started again, also when the task was reopened since without a session (by a
    change of its status, ADR-108); and a session this watch started itself is never followed by another start (at
    most one start per stop of a person-caused session; the notice then waits for the next session a person or HOT-51
    starts)."""
    row = connection.execute(_RESTART_FACTS, (session,)).fetchone()
    return row is not None and _restarts(connection, task, session, (row[0], row[1], row[2], bool(row[3])), now)


def _start_at(connection: Connection, task_id: UUID, now: datetime) -> datetime:
    """The time of a new main session of the task: at least one tick after its newest main session (`_start`)."""
    from agent_hub.tasks.service import TICK  # noqa: PLC0415 - the tasks area imports this one

    newest = connection.execute(
        "SELECT max(created_at) FROM hub.session WHERE task_id = %s AND depth = 0", (task_id,)
    ).fetchone()
    return now if newest is None or newest[0] is None else max(now, cast(datetime, newest[0]) + TICK)


def _placement(
    connection: Connection, task_id: UUID, *, wg_id: UUID, owner_id: UUID, at: datetime, online_seconds: int
) -> Decision:
    """The placement of a new main session of the task (`load.decide` with the task's pin and model)."""
    return load.decide(
        connection,
        wg_id,
        at,
        online_seconds,
        pin=load.task_pin(connection, task_id),
        owner=owner_id,
        task=task_id,
        model=load.task_model(connection, task_id),
    )


def placement(connection: Connection, task: TaskRow, now: datetime, online_seconds: int) -> Decision:
    """The placement `_start` would decide for the task now, read without the task's row (`decided` of `_start`): the
    sweep of auto-fix decides it before it tries the row, so the placement's reads never run under a held task row
    (Review 1 of #2562). The caller locks the row next and passes it on only while the task's workgroup and owner are
    the ones read here."""
    at = _start_at(connection, task.id, now)
    return _placement(
        connection, task.id, wg_id=task.wg_id, owner_id=task.owner_id, at=at, online_seconds=online_seconds
    )


def _start(
    connection: Connection,
    task: TaskRow,
    *,
    now: datetime,
    online_seconds: int,
    effects: Effects,
    reason: str = WAKE_REASON,
    placed: Callable[[], None] | None = None,
    later: bool = False,
    decided: Decision | None = None,
) -> str:
    """A new main session of the task for the notice (or, `reason` `platform_conflict_fix`, for an order of auto-fix,
    ADR-1088 section 6a), created at least one tick after the task's newest main session
    (as `agent_hub.tasks.service._prompt_time`: the order of the sessions never depends on a clock read before the
    locks were taken). `placed` runs after the placement is decided and before the session is created and audited: the
    sweep of auto-fix takes the audit lock there (`autofix.wake`), so the placement's reads run without it; it may
    raise to give the start up. `later` (a report, `_wake`): the session is created waiting and placed by the
    scheduler's worker right after the answer (`scheduler.core.after_answer`, ADR-2431), since one report may start a
    session for each of its `ITEMS_MAX` items (100 placements took about 1.4 s inside the request, #2397 on `develop`,
    V17). `decided`: the placement the caller decided before it took the task's row (`placement`; the sweep of
    auto-fix, so it holds no row while the placement reads).

    After a start without a model access the hub chooses the program it chose itself again before the placement
    (`agent_hub.sessions.rechoice.after_failure`; a report starts at most `STARTS_PER_REPORT` tasks, so it makes no more
    choices than that). With `decided` that runs under the audit lock `placed` tries, as every choice does, and when the
    program changed the placement decided for the former one is void: the scheduler's worker places the session, as for
    `later`, so no placement reads under the row."""
    from agent_hub.sessions import rechoice  # noqa: PLC0415 - its imports reach this area

    at = _start_at(connection, task.id, now)
    if decided is not None and placed is not None:
        placed()
        placed = None
    if rechoice.after_failure(connection, task, at) and decided is not None:
        decided, later = None, True
    decision: Decision
    if decided is not None:
        decision = decided
    elif later:
        decision = AFTER_ANSWER
        after_answer(effects, task.wg_id)
    else:
        decision = _placement(
            connection, task.id, wg_id=task.wg_id, owner_id=task.owner_id, at=at, online_seconds=online_seconds
        )
    if placed is not None:
        placed()
    created = UUID(uuid7(int(at.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(connection, task, created, decision, at, actor=HUB, effects=effects, reason=reason)
    return "started"


@dataclass(frozen=True)
class Watched:
    """The task of a link the device watches, its newest main session and that session's state; `task_open` False
    for a closed task's link watched only for its pending auto-merge outcome (module docstring, "Closed tasks")."""

    org_id: UUID
    task_id: UUID
    session_id: UUID
    session_state: str
    task_open: bool = True


def _watched(connection: Connection, view: DeviceView, device: UUID, item: Item) -> Watched | None:
    """The scope of a link the device watches (module docstring, "Report"), else None: outside its workgroups, unknown,
    of a closed task without a pending auto-merge outcome, of a task whose newest main session is on another device,
    or told to a session that is not that one."""
    if not view.reads_wg(item.wg_id):
        return None
    return _scope_of(device, item, connection.execute(_LINK, (item.wg_id, item.epoch, item.tag)).fetchone())


def _scope_of(device: UUID, item: Item, row: tuple[Any, ...] | None) -> Watched | None:
    """`_watched`'s rule on a `_LINK` row of the item's link (None: no such link)."""
    if row is None or (row[1] == "closed" and not row[6]) or row[2] is None or str(row[4]) != str(device):
        return None
    if item.told_session_id is not None and item.told_session_id != str(row[2]):
        return None
    scope = (cast(UUID, row[5]), cast(UUID, row[0]), cast(UUID, row[2]), cast(str, row[3]))
    return Watched(*scope, task_open=row[1] != "closed")


_LINK_MANY = (
    f"SELECT l.wg_id, l.epoch, l.tag, {_TASK}, CASE WHEN i.task_id IS NULL THEN t.state ELSE 'open' END, n.id,"
    f" n.state, n.device_id, t.org_id, {_PENDING}"
    " FROM unnest(%s::uuid[], %s::int[], %s::text[]) k(wg, epoch, tag)"
    " JOIN hub.pr_link l ON l.wg_id = k.wg AND l.epoch = k.epoch AND l.tag = k.tag"
    f" JOIN hub.task t ON t.id = l.task_id{_WATCHER}"
    f" LEFT JOIN LATERAL ({NEWEST_MAIN.format(task=_TASK)}) n ON true"
)
"""`_LINK` of several links in one statement, each row led by its link's key (`_links_all`)."""


def _links_all(connection: Connection, keys: list[tuple[str, int, str]]) -> dict[tuple[str, int, str], tuple[Any, ...]]:
    """The `_LINK` row of every link of `keys` that exists, by its key, in one statement (`_LINK_MANY`)."""
    if not keys:
        return {}
    rows = connection.execute(
        _LINK_MANY, ([key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys])
    ).fetchall()
    return {(str(row[0]), int(row[1]), str(row[2])): tuple(row[3:]) for row in rows}


def _audit(connection: Connection, device: UUID, item: Item, scope: Watched, *, event: str, now: datetime) -> None:
    """`pr.conflict {epoch, event}` on the task (actor the device, target the link): a new conflict was `detected`, a
    session was `told` of it, or a session was `started` for it; kept for the report's one append (`report`)."""
    hold(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action=AUDIT,
            result="ok",
            org_id=scope.org_id,
            wg_id=UUID(item.wg_id),
            task_id=scope.task_id,
            session_id=scope.session_id,
            device_id=device,
            target_kind="pr_link",
            target_id=item.tag,
            detail={"epoch": item.epoch, "event": event},
        ),
    )


def _conflict(
    connection: Connection,
    item: Item,
    scope: Watched,
    *,
    told_key: str | None,
    now: datetime,
    wake: Any,
    kept: Mapping[tuple[str, int, str], bool] | None = None,
) -> str | None:
    """The `wake` of a conflict item (module docstring), None for one without `told_session_id` and `notice`; a notice
    the report kept before its first item (`kept`, `_kept_notices`: True, or False when the task row was held) is not
    probed and kept again here. A reminder of the told conflict was counted before the report's first item
    (`_reminders_taken`)."""
    if item.told_session_id is not None:
        if told_key == item.conflict_key:
            return "told"  # told before: nothing changes
        _told(connection, item, scope.task_id, item.told_session_id, now)
        return "told"
    if item.notice is None:
        return None
    if told_key == item.conflict_key:
        _drop_notice(connection, item)
        return "told"
    link = (item.wg_id, item.epoch, item.tag)
    if kept is not None and link in kept:
        free = kept[link]
    else:
        free = _task_free(connection, scope.task_id, write=False)
        if free:
            _keep_notice(connection, item, scope.task_id, now)
    if not free:
        return "waits"  # the row is held `FOR UPDATE` (a write of its rank): the device reports it again next tick
    return "live" if scope.session_state not in ENDING else cast(str, wake(scope.task_id, scope.session_id))


def _one(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    item: Item,
    *,
    now: datetime,
    online: int,
    effects: Effects,
    locked: frozenset[UUID],
    prefetched: automerge.Prefetched,
    core_org: str | None = None,
    moved: list[tuple[str, int, str]] | None = None,
    reported: list[tuple[Item, Stored]] | None = None,
) -> tuple[dict[str, Any], list[str], list[str], Framed | None]:
    """The answer of one item, the `pr.conflict` events it audited, the auto-merge events it audited (counted after
    the commit) and what decides its live frame after the report's last item (`Framed`, None for an item that sends
    none); a session is started only for a task whose prompt lock the report took first (`locked`) - a session that
    ended after the report took its locks waits for the next report. An item with `auto_merge` is decided by
    `agent_hub.automerge.store.decide` (ADR-695 section 10 points 4 and 6) after its merge state was kept; the item of
    a closed task (found only while its auto-merge outcome is pending) is only decided and renews `polled_at`: no merge
    state, no notice, no session, no audit (module docstring, "Closed tasks"). The pull request the item names is kept
    as in the report's batch (`_named` with the core organization `core_org`). `reported` gets the item of an open task
    with what was stored of it (`_standstills`)."""
    scope = _watched(connection, view, device, item)
    if scope is None:
        return _not_found(item), [], [], None
    named = Named(moved)
    if (pull := _named(item, scope.org_id, core_org)) is not None:
        named[(item.wg_id, item.epoch, item.tag)] = pull
    stored = Stored(None, None, False)
    if scope.task_open:  # a closed task stores nothing of the watch: a reopened task detects the conflict anew
        row = connection.execute(
            f"SELECT w.conflict_key, w.state, w.checked_at, {_STANDS} FROM hub.pr_link_watch w"
            " WHERE w.wg_id = %s AND w.epoch = %s AND w.tag = %s",
            (item.wg_id, item.epoch, item.tag),
        ).fetchone()
        previous, stands = (None, ()) if row is None else (tuple(row[:3]), tuple(row[3:]))
        told_key = _watch(connection, item, scope.task_id, now, named)
        stored = Stored(previous, told_key, _text(connection, item, now), *stands)
        if reported is not None:
            reported.append((item, stored))
    else:  # only the assignment order: the link moves to the end like every reported one, its stored state stays
        _polled(connection, item, now, named)
    return _rest(
        connection,
        device,
        item,
        scope,
        stored,
        now=now,
        online=online,
        effects=effects,
        locked=locked,
        prefetched=prefetched,
    )


def _not_found(item: Item) -> dict[str, Any]:
    return {"wg_id": item.wg_id, "epoch": item.epoch, "tag": item.tag, "found": False}


def _rest(
    connection: Connection,
    device: UUID,
    item: Item,
    scope: Watched,
    stored: Stored,
    *,
    now: datetime,
    online: int,
    effects: Effects,
    locked: frozenset[UUID],
    prefetched: automerge.Prefetched,
    kept: Mapping[tuple[str, int, str], bool] | None = None,
) -> tuple[dict[str, Any], list[str], list[str], Framed | None]:
    """`_one` of an item whose link the device watches (`scope`) once its watch is stored (`stored`): its auto-merge
    decision, its conflict events and what decides its live frame; `kept` the notices the report kept before its first
    item (`_kept_notices`)."""
    answer: dict[str, Any] = {"wg_id": item.wg_id, "epoch": item.epoch, "tag": item.tag, "found": True}
    previous, told_key, texted = stored.previous, stored.told_key, stored.texted
    merged: list[str] = []
    if item.auto_merge is not None:
        key = (item.wg_id, item.epoch, item.tag)
        reporter = automerge.Scope(device, scope.session_id)
        # a link the device could not open: it hands no tell of the answer, so no kept notice goes with it
        reported = replace(item.auto_merge, unopened=item.reason == UNOPENED)
        answer["auto_merge"], merged = automerge.decide(
            connection, key, reported, reporter, now=now, prefetched=prefetched
        )
    events: list[str] = []
    if not scope.task_open:  # a closed task: no notice, no session, no audit, no frame (its stored state stays)
        return answer, events, merged, None
    if item.state == "conflict":
        events = _conflict_events(
            connection,
            (device, item, scope),
            previous=previous,
            told_key=told_key,
            answer=answer,
            now=now,
            online=online,
            effects=effects,
            locked=locked,
            kept=kept,
        )
    changed = _shown_anew(previous, item, now) or texted or item.reminded is not None
    return answer, events, merged, Framed(item, scope.org_id, changed)


@dataclass(frozen=True)
class Framed:
    """An item of an open task whose live frame `report` decides after its last item (`_frames`): its organization,
    and whether the item changed its kept state, its text or the time it was last told (`_shown_anew`, `_text`,
    `Item.reminded`), which sends the frame whatever its `untold`."""

    item: Item
    org_id: UUID
    changed: bool


Batched = tuple[Watched, Stored] | None
"""An item of a report's batch (`_batch`): the scope of its link and what was stored of it, None for a link the device
does not watch (answered `found: false`)."""


def _batch(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    items: list[Item],
    locked: frozenset[UUID],
    *,
    now: datetime,
    core_org: str | None = None,
    moved: list[tuple[str, int, str]] | None = None,
) -> dict[tuple[str, int, str], Batched]:
    """The scopes and the stored watch of a report's items in a few statements for all of them (ADR-1191: they were
    four to six round trips per link): one read of the links (`_links_all`) after the report took its locks, as the
    read item by item did, then `_watch` and `_text` of the items of open tasks (`_watch_all`) and `_polled` of those
    of closed tasks (`_POLLED_MANY`). Left to `_one` item by item, and so not in the answer, are an item whose link the
    report names more than once (each sees the one before) and an item of a task in `locked` - a task the report may
    start a main session for, which changes the scope of the task's later items. Every other item's scope changes only
    with a new main session of its task started by another request: a start audits, so while the report holds the audit
    lock (an item that audits, `_lock`) none commits in between; a report without one reads the scopes once after its
    locks, as a report a moment earlier would have read them."""
    counts = Counter((item.wg_id, item.epoch, item.tag) for item in items)
    single = [item for item in items if counts[(item.wg_id, item.epoch, item.tag)] == 1]
    rows = _links_all(connection, [(item.wg_id, item.epoch, item.tag) for item in single if view.reads_wg(item.wg_id)])
    found: dict[tuple[str, int, str], Batched] = {}
    open_items: list[tuple[Item, UUID]] = []
    closed: list[Item] = []
    scopes: dict[tuple[str, int, str], Watched] = {}
    named = Named(moved)
    for item in single:
        key = (item.wg_id, item.epoch, item.tag)
        row = rows.get(key) if view.reads_wg(item.wg_id) else None
        if row is not None and row[0] in locked:
            continue  # item by item (`_one`)
        scope = _scope_of(device, item, row)
        if scope is None:
            found[key] = None
            continue
        scopes[key] = scope
        if (pull := _named(item, scope.org_id, core_org)) is not None:
            named[key] = pull
        if scope.task_open:
            open_items.append((item, scope.task_id))
        else:
            closed.append(item)
    stored = _watch_all(connection, open_items, now, named)
    if closed:
        _poll(connection, _POLLED_MANY, closed, now, named)
    for key, scope in scopes.items():
        found[key] = (scope, stored.get(key, Stored(None, None, False)))
    return found


def _untold_all(
    connection: Connection, items: list[Item], *, now: datetime, online: int
) -> dict[tuple[str, int, str], Any]:
    """`untold` of every reported link, one statement per workgroup of the report (`untold`), by `(wg_id, epoch,
    tag)`; a link within the bound or not untold is not in the answer."""
    wanted: dict[str, list[tuple[int, str]]] = {}
    for item in items:
        wanted.setdefault(item.wg_id, []).append((item.epoch, item.tag))
    found: dict[tuple[str, int, str], Any] = {}
    for wg_id, links in wanted.items():
        for (epoch, tag), shown in untold(
            connection, UUID(wg_id), list(dict.fromkeys(links)), now=now, online_seconds=online
        ).items():
            found[(wg_id, epoch, tag)] = shown
    return found


def _frames(
    connection: Connection,
    framed: list[Framed],
    before: dict[tuple[str, int, str], Any],
    *,
    now: datetime,
    online: int,
    effects: Effects,
) -> None:
    """The live frame of every link the report changed what a reader is shown of (PR-LIST-OPEN), in the order of the
    items: its kept state or text (`Framed.changed`), or its `untold` - also a session told, a session started or
    another reason, which leave the state as it was. `untold` is compared between the report's start (`before`) and
    its end, one statement per workgroup each (`_untold_all`), not two per link: read per item it cost two plans of
    about 0.3 ms each per link (ADR-1191). A frame carries the link's state at the end of the report, so a session the
    report started for a task also frames that task's other reported links, which a read right after each item did not
    see. The `watch` of the framed links is read once per workgroup (`watches`), not once per link (a hundred reads for
    a report of a hundred notices, ADR-2431)."""
    if not framed:
        return
    after = _untold_all(connection, [entry.item for entry in framed], now=now, online=online)
    sent: list[tuple[Framed, tuple[str, int, str], Any]] = []
    links: dict[str, list[tuple[int, str]]] = {}
    for entry in framed:
        key = (entry.item.wg_id, entry.item.epoch, entry.item.tag)
        shown = after.get(key)
        if entry.changed or shown != before.get(key):
            sent.append((entry, key, shown))
            links.setdefault(key[0], []).append((key[1], key[2]))
    kept = {
        wg_id: watches(connection, UUID(wg_id), list(dict.fromkeys(wanted)), now=now) for wg_id, wanted in links.items()
    }
    for entry, key, shown in sent:
        _send(effects, entry.org_id, key, kept[key[0]].get((key[1], key[2])), shown)


def _conflict_events(
    connection: Connection,
    reported: tuple[UUID, Item, Watched],
    *,
    previous: tuple[Any, ...] | None,
    told_key: str | None,
    answer: dict[str, Any],
    now: datetime,
    online: int,
    effects: Effects,
    locked: frozenset[UUID],
    kept: Mapping[tuple[str, int, str], bool] | None = None,
) -> list[str]:
    """The `pr.conflict` events of a conflict item of an open task, audited (`_one`; `reported` is the device, the item
    and its scope); its `wake` set on `answer`; `kept` as `_conflict` takes it."""
    device, item, scope = reported
    events: list[str] = []
    if previous is None or previous[0] != item.conflict_key:
        events.append("detected")

    def wake(task_id: UUID, session: UUID) -> str:
        if task_id not in locked:
            return "waits"
        return _wake(connection, task_id, session, now=now, online_seconds=online, effects=effects)

    found = _conflict(connection, item, scope, told_key=told_key, now=now, wake=wake, kept=kept)
    if found is not None:
        answer["wake"] = found
    if found == "started" or (found == "told" and item.told_session_id is not None and told_key != item.conflict_key):
        events.append(found)
    for event in events:
        _audit(connection, device, item, scope, event=event, now=now)
    return events


FRAME = "pr_watch"
"""The live frame of a link whose kept state or `untold` a report or the job `contexts.pr_watch_untold` changed, or
whose watch row the job `contexts.pr_watch_outcomes` wrote from the hub's reader (`reader_frames`) (module docstring,
"Live"; contracts/changes/PR-LIST-OPEN.md, ADR-608): `{wg_id, epoch, tag, watch, untold}`, only to the readers of the
link's workgroup. The job `contexts.link_states` sends it with `fork: true` for a link whose row says so since its pass
(contracts/changes/PR-LINK-FORK.md)."""


def _shown_anew(previous: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether the report changes what a reader is shown of the link (`watch`): a first report, another state, another
    conflict, or a state the hub no longer called current read again; a `checking` of a stored state changes nothing
    of it (only the assignment order), and a report that only confirms a current state sends nothing."""
    if previous is None:
        return True
    if item.state == "checking":
        return False
    key = item.conflict_key if item.state == "conflict" else None
    stale = cast(datetime, previous[2]) < now - timedelta(seconds=CURRENT_S)
    return bool(previous[1] != item.state or previous[0] != key or stale)


def autofix_on(switches: Switches | None) -> bool:
    """Whether auto-fix is on for the hub of `switches` (ADR-1088; None: a caller without switches, off)."""
    from agent_hub.autofix import store as autofix  # noqa: PLC0415 - auto-fix imports this module

    return autofix.enabled(switches)


def link_frames(
    connection: Connection,
    effects: Effects,
    org_id: UUID,
    wg_id: UUID,
    links: Sequence[tuple[int, str]],
    *,
    now: datetime,
    shown: Mapping[tuple[int, str], Any],
    fork: bool = False,
) -> None:
    """The `pr_watch` frame `{wg_id, epoch, tag, watch, untold}` of each link `(epoch, tag)` of the workgroup, in the
    order of `links`, with its `watch` as the list serves it and its `untold` (`shown`, null for a link it does not
    name: within the bound), sent after the commit (`effects`): a client sets or clears both from it, so the line never
    mixes a new state with an old reason. One read for all of them (`watches`), never one per link: a member's request
    sends 50 of them while it holds the audit lock and the names lock (`agent_hub.pulls.linked.named_by_member`), and
    every writer that waits for one of them waits for each read (ADR-1191 section 2). With `fork` each frame says that
    the pull request is from a fork; without it a frame says nothing of that, and a client keeps what it knows."""
    kept = watches(connection, wg_id, list(links), now=now)
    for epoch, tag in links:
        link = (str(wg_id), epoch, tag)
        _send(effects, org_id, link, kept.get((epoch, tag)), shown.get((epoch, tag)), fork=fork)


READER_ENDED_MAX = 200
"""The links one pass of `reader_ended` settles at most (the rest in the next pass)."""
_READER_TARGET = "CASE WHEN cp.state = 'open' THEN 'checking' ELSE cp.state END"
"""The watch state `reader_ended` stores: the reader's `merged` or `closed`, and `checking` for a pull request the
reader keeps open again - reopened after a pass stored `closed` - so the link is open again."""
_ONE_PULL = reader_rule.TIED.format(
    wg="l.wg_id",
    root="(coalesce(l.same_epoch, l.epoch), coalesce(l.same_tag, l.tag))",
    pull="cr.org_id, cr.full_name, w.number",
).replace("{newest}", merge_requests.NEWEST_ROW.format(alias="n", wg="g.wg_id", epoch="g.epoch", tag="g.tag"))
"""Whether every tie of the links marked as one with `l` says the pull request its watch row names."""
_READER_ENDED = (
    "WITH ended AS (SELECT w.ctid AS row_id, c.state, c.org_id FROM hub.pr_link_watch w"
    f" CROSS JOIN LATERAL (SELECT {_READER_TARGET} AS state, t.org_id FROM hub.pr_link l"
    " JOIN hub.task t ON t.id = l.task_id"
    " JOIN hub.core_repo cr ON cr.id = w.repo_id AND cr.unlisted_at IS NULL AND cr.coordinated"
    " AND cr.read_error IS NULL AND cr.read_failure IS NULL AND cr.reader = 'ok'"
    " JOIN hub.core_pull cp ON cp.repo_id = cr.id AND cp.number = w.number"
    " WHERE l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag AND l.outcome IS NULL AND t.state = 'closed'"
    " AND CASE WHEN (cp.state IN ('merged', 'closed') AND w.state <> cp.state)"
    " OR (cp.state = 'open' AND w.state = 'closed') THEN"
    " EXISTS (SELECT 1 FROM hub.core_pull_task x WHERE x.repo_id = w.repo_id AND x.number = w.number"
    f" AND x.task_id = l.task_id) AND (cp.state = 'open' OR {_ONE_PULL}) END OFFSET 0) c"
    " WHERE w.repo_id IS NOT NULL AND w.state <> 'merged'"
    ' ORDER BY w.wg_id, w.epoch, w.tag COLLATE "C" LIMIT %s FOR UPDATE OF w SKIP LOCKED)'
    " UPDATE hub.pr_link_watch w SET state = e.state, conflict_key = NULL, conflict_since = NULL,"
    " conflict_at = NULL, reason = NULL, checked_at = GREATEST(%s, w.checked_at), polled_at = %s FROM ended e"
    " WHERE w.ctid = ANY(ARRAY(SELECT row_id FROM ended)) AND w.ctid = e.row_id"
    " RETURNING w.wg_id, w.epoch, w.tag, e.org_id"
)
"""The links `reader_ended` settles (module docstring, "Closed tasks"): of a closed task, without an outcome, whose
watch row names a pull request (`repo_id`, `number`) the hub's own records tie to the link's own task
(`hub.core_pull_task`) in a repository the reader keeps current (the repository conditions of `_PULL_STATE`; the hub's
state, never a device's word), and whose kept state is not `merged` and differs from the reader's: ended (`merged`,
`closed`), or open again after a stored `closed` (reopened). Where a tie of a link marked as one with it, or its own
newest one, says another pull request, it is not known which one the links are, and no end is stored (`_ONE_PULL`,
looked up only for a link that would end); open again needs no more than the row's own tie, because the links are open
while one of these pull requests is. It sets `state`, `checked_at` (never back: a later stored time stays) and
`polled_at` and clears the conflict columns and `reason`. A row another writer holds is left to the next pass
(`SKIP LOCKED`).
The candidates are read by index, never by a scan of a whole table (ADR-1191, REVIEW.md E-87): the
watch rows that name a pull request and are not `merged` in the order of their keys from the partial index
`pr_link_watch_reader` (migration `20261222225014_pr_link_watch_reader`), each one's link, task, repository, pull
request and tie by primary or unique key in a lateral subquery the planner keeps per row (`OFFSET 0`), and the update
finds the rows it locked by their row address (`ctid`, stable while the transaction holds the row lock)."""
Settled = list[tuple[UUID, str, int, str]]
"""`(org, wg, epoch, tag)` of each link `reader_ended` settled."""


def reader_ended(connection: Connection, *, now: datetime) -> Settled:
    """Store the state the hub's reader keeps of every link of `_READER_ENDED` (read now): `merged` or `closed`, so it
    has ended for every reader of the watch state, or `checking` for one reopened, so it is open again; at most
    `READER_ENDED_MAX` per pass, in one statement, which is all the caller's transaction holds locks for (its frames
    follow after the commit, `reader_frames`). No device is asked and nothing is read at GitHub (KONZEPT E-88, E-93);
    the link's task stays closed and nothing is audited, as for a report that confirms a state."""
    rows = connection.execute(_READER_ENDED, (READER_ENDED_MAX, now, now)).fetchall()
    return [(cast(UUID, row[3]), str(row[0]), int(row[1]), str(row[2])) for row in rows]


def reader_frames(connection: Connection, settled: Settled, *, now: datetime, effects: Effects) -> None:
    """The `pr_watch` frame of every link `reader_ended` settled, read after its commit (a read, no lock): the `watch`
    of a workgroup's links in one read (`watches`), so one statement per workgroup, never one per link; each frame with
    `untold` null (a closed task's link is never past the bound)."""
    by_wg: dict[str, list[tuple[UUID, int, str]]] = {}
    for org_id, wg_id, epoch, tag in settled:
        by_wg.setdefault(wg_id, []).append((org_id, epoch, tag))
    for wg_id, links in by_wg.items():
        kept = watches(connection, UUID(wg_id), [(epoch, tag) for _org, epoch, tag in links], now=now)
        for org_id, epoch, tag in links:
            _send(effects, org_id, (wg_id, epoch, tag), kept.get((epoch, tag)), None)


def _send(
    effects: Effects, org_id: UUID, link: tuple[str, int, str], kept: Any, shown: Any, *, fork: bool = False
) -> None:
    """Queue the `pr_watch` frame of the link with its `watch` (`kept`) and `untold` (`shown`) (`link_frames`)."""
    wg_id, epoch, tag = link
    data = {"wg_id": wg_id, "epoch": epoch, "tag": tag, "watch": kept, "untold": shown}
    if fork:
        data["fork"] = True
    effects.org_frame(org_id, FRAME, data, wg_id=wg_id)


_KEY_SHARE = (
    "SELECT 1 FROM hub.pr_link l WHERE (l.wg_id, l.epoch, l.tag) IN"
    " (SELECT * FROM unnest(%s::uuid[], %s::int[], %s::text[]))"
    ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR KEY SHARE'
)
"""The key share of every reported link's row, in the order of the keys (`_lock`)."""


def _lock(connection: Connection, view: DeviceView, device: UUID, items: list[Item], now: datetime) -> frozenset[UUID]:
    """The locks of the report, taken before any other lock of the transaction: the prompt locks, then a key share of
    the reported links' rows, then the audit lock - before any watch, notice or task row (`agent_hub.tasks.service.
    _prompt_time` takes the prompt lock, then the audit lock, then rows):

    - the prompt lock of every task the report may start a main session for (an item with a notice and no told session
      of an open task whose newest main session ended, and which the conditions of a start decided before the report's
      locks admit, `_startable`: also an untold conflict and a task row no other writer holds), at most the first
      `STARTS_PER_REPORT` such tasks in the order of the items, locked in the order of the task IDs, so a person's
      follow-up of that task waits for the start and is received after the new session (never before it); these tasks
      are returned - no other task gets a start: the notice of a task the conditions refuse waits for the task's next
      session, or is answered `told`, and takes no place of the bound, and the notice of a task beyond the bound is
      kept and waits for the device's next report (ADR-2431);
    - a key share of every reported link's row (`hub.pr_link`, in the order of the links), in every report: the lock
      the report's inserts take for their foreign key, taken before any watch row - `contexts.store.link_pr` and
      `pr unlink` lock the link's row, then audit, then touch its watch row, so the report never holds a watch row
      while it waits for a link's row;
    - when an item is a conflict (`pr.conflict`) or carries `auto_merge` (`pr.auto_merge`, ADR-695), or the report ends
      a conflict whose standstill a person is or may be shown (`_SHOWN_ENDS`: the attention record needs the lock) -
      only the
      first two audit here; the route tries the lock for the row of any other report at its end and never waits for it
      (`agent_hub.http.writelog.append_first`) -, then the audit lock, so the report never holds a link's watch row or
      its auto-merge state while it waits for the audit lock (`agent_hub.automerge.store.set_link` takes the link's
      key share and then the audit lock before its rows as well).

    Task rows come after the audit lock and are never waited for (`_task_free`): a session's transition and
    `POST /v1/device/pr-outcomes` lock the task row first and audit afterwards."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports this one

    # an item a session reports told is answered `told` and wakes nothing (`_conflict`)
    noticed = [item for item in items if item.notice is not None and item.told_session_id is None]
    noticed = [item for item in noticed if view.reads_wg(item.wg_id)]
    # the scopes of the items with a notice in one statement (`_links_all`), as `_watched` reads them one by one
    rows = _links_all(connection, list(dict.fromkeys((item.wg_id, item.epoch, item.tag) for item in noticed)))
    candidates: dict[UUID, UUID] = {}
    ended: list[tuple[UUID, Item]] = []
    for item in noticed:
        scope = _scope_of(device, item, rows.get((item.wg_id, item.epoch, item.tag)))
        if scope is not None and scope.task_open and scope.session_state in ENDING:
            candidates.setdefault(scope.task_id, scope.session_id)
            ended.append((scope.session_id, item))
    tasks = frozenset(_startable(connection, candidates, ended, now))
    for task_id in sorted(tasks, key=str):
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    # one statement for every link (a report holds at least one item, `WatchRequest`), locked in the order of the keys
    # (the lock is taken above the sort), as the statement per link took them: one round trip, not one per link
    keys = sorted({(item.wg_id, item.epoch, item.tag) for item in items})
    connection.execute(_KEY_SHARE, ([key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys]))
    audits = any(item.state == "conflict" or item.auto_merge is not None for item in items)
    if audits or cast(tuple[bool], connection.execute(_SHOWN_ENDS, _keys_of(keys)).fetchone())[0]:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    return tasks


def _kept_notices(
    connection: Connection, items: list[Item], batch: dict[tuple[str, int, str], Batched], now: datetime
) -> dict[tuple[str, int, str], bool]:
    """The notices of the report's batched items that `_conflict` keeps - a conflict item with a notice and no told
    session, of an open task, whose key no session of the task was told of - kept before the report's first item, in
    two statements for all of them instead of two per item (ADR-2431): the key share of their task rows
    (`_tasks_free`), then the notices of the free ones (`_keep_notices`). By link: True when kept, False when the task
    row is held (the item `waits`). A batched item's task is none the report may start (`_batch` leaves those to
    `_one`, which probes and keeps its own), so no start of the report reads these notices before their item."""
    wanted: list[tuple[Item, UUID]] = []
    for item in items:
        entry = batch.get((item.wg_id, item.epoch, item.tag))
        if entry is None or item.state != "conflict" or item.told_session_id is not None or item.notice is None:
            continue
        scope, stored = entry
        if scope.task_open and stored.told_key != item.conflict_key:
            wanted.append((item, scope.task_id))
    free = _tasks_free(connection, [task_id for _item, task_id in wanted])
    _keep_notices(connection, [(item, task_id) for item, task_id in wanted if free[task_id]], now)
    return {(item.wg_id, item.epoch, item.tag): free[task_id] for item, task_id in wanted}


@dataclass(frozen=True)
class Taken:
    """What a report says of the reminders its sessions took (`_reminders_taken`)."""

    stale: frozenset[int] = frozenset()
    """The places of the items whose reminder the hub no longer waits for: nothing of them is stored."""
    counted: tuple[tuple[Any, ...], ...] = ()
    """Each counted reminder as `_reminded_sql` answers it."""
    shown: frozenset[UUID] = frozenset()
    """The tasks whose attention record showed the standstill of a counted one."""


_HELD_WATCHES = (
    "SELECT w.wg_id, w.epoch, w.tag,"
    " CASE WHEN w.remind_limit_at IS NOT NULL AND w.state = 'conflict' THEN w.remind_limit_task END"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) k(wg, epoch, tag)"
    " JOIN hub.pr_link_watch w ON w.wg_id = k.wg AND w.epoch = k.epoch AND w.tag = k.tag"
    ' ORDER BY w.wg_id, w.epoch, w.tag COLLATE "C" FOR UPDATE OF w'
)
"""The watch rows of a report with a reminder, every one locked in the order of their keys as `_WATCH_MANY` locks them,
before the reminders write some of them; each with the task that shows its standstill."""


def _reminders_taken(
    connection: Connection, view: DeviceView, device: UUID, items: list[Item], now: datetime
) -> Taken:
    """The reminders of the report's items, counted before anything else of the report is stored: three statements for
    all of them instead of some per item (ADR-1191), none for a report without one, each link once, also where the
    report names it twice. A reminder names the conflict and the time of its last prompt (`_reminded_sql`). One the hub
    does not keep so any more - a report that arrives again, after a clean read, a newer head or the reminder itself -
    is older than the link's stored state, so its item is left out of the report (`stale`): it would bring back a
    conflict that ended and what was told of it. An item of a link the device does not watch is answered as ever."""
    named = [(index, item) for index, item in enumerate(items) if item.reminded is not None]
    named = [(index, item) for index, item in named if view.reads_wg(item.wg_id)]
    if not named:
        return Taken()
    rows = _links_all(connection, list(dict.fromkeys((item.wg_id, item.epoch, item.tag) for _index, item in named)))
    wanted: dict[tuple[str, int, str], tuple[Item, Watched]] = {}
    known: list[tuple[int, Item]] = []
    for index, item in named:
        key = (item.wg_id, item.epoch, item.tag)
        scope = _scope_of(device, item, rows.get(key))
        if scope is not None and scope.task_open:
            known.append((index, item))
            wanted.setdefault(key, (item, scope))
    if not known:
        return Taken()
    keys = sorted({(item.wg_id, item.epoch, item.tag) for item in items if view.reads_wg(item.wg_id)})
    held_rows = connection.execute(_HELD_WATCHES, _keys_of(keys)).fetchall()
    shown = {(str(row[0]), int(row[1]), str(row[2])): row[3] for row in held_rows}
    counted = _reminded(connection, list(wanted.values()), now)
    fits: dict[tuple[str, int, str], tuple[str | None, datetime | None]] = {}
    for row in counted:
        key = (str(row[0]), int(row[1]), str(row[2]))
        item = wanted[key][0]
        fits[key] = (item.conflict_key, item.reminded)
    return Taken(
        frozenset(
            index
            for index, item in known
            if fits.get((item.wg_id, item.epoch, item.tag)) != (item.conflict_key, item.reminded)
        ),
        tuple(counted),
        frozenset(task for key in fits if (task := shown.get(key)) is not None),
    )


def _known(item: Item) -> dict[str, Any]:
    """The answer of an item `_reminders_taken` left out: the hub has the reminder, or the conflict it named ended."""
    return {"wg_id": item.wg_id, "epoch": item.epoch, "tag": item.tag, "found": True, "wake": "told"}


def _guard_reminded(connection: Connection, taken: Taken, device: UUID, now: datetime, *, records: str) -> bool:
    """The guard counts the counted reminders of core pull requests as its own notices, audited
    (`openpulls.store.reminded`; `records` the level of its notice records); whether there were such."""
    from agent_hub.openpulls import store as guard  # noqa: PLC0415 - the guard imports this module

    core = [guard.Reminded(*row[3:]) for row in taken.counted if row[3] is not None]
    return guard.reminded(connection, core, device, now, records=records)


_SHOWN_ENDS = (
    "SELECT EXISTS (SELECT 1 FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) k(wg, epoch, tag)"
    " JOIN hub.pr_link_watch w ON w.wg_id = k.wg AND w.epoch = k.epoch AND w.tag = k.tag"
    " WHERE w.state = 'conflict' AND (w.remind_limit_at IS NOT NULL OR (w.repo_id IS NULL AND w.told_at IS NOT NULL)))"
)
"""Whether a person is shown the standstill of a conflict of one of the links, or may be by the time the report reads
it, which a report without a conflict then ends (`_lock`, `_standstills`); by their keys."""


def _standstills(
    connection: Connection,
    reported: Sequence[tuple[Item, Stored]],
    taken: frozenset[UUID],
    *,
    now: datetime,
    effects: Effects,
) -> None:
    """What the report changes of the standstills a person is shown (module docstring, "A conflict that stands still"),
    with the attention record of every one of their tasks in this transaction, so their events follow its commit
    (KONZEPT E-105); their number is bounded by the items of a report (`ITEMS_MAX`) alone. `reported`: every item of an
    open task with what was stored of it, `taken`: the tasks shown whose reminder a session took. A conflict that still
    stands `REPEAT_AFTER` after its last reminder, or whose reminder no session took, is recorded (`reminders_used_up`);
    one that was recorded and ended or moved to another head is taken back. An item without either reads nothing. The
    audit lock the records need is held already (`_lock`). Should it not be, it is not waited for behind the report's
    row locks: the one record a report without it may end is found by the job `attention.recheck`."""
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area imports this one

    due: dict[tuple[str, int, str], None] = {}
    ended = set(taken)
    for item, stored in reported:
        if item.state == "checking":
            continue
        stands = item.state == "conflict" and stored.told_key == item.conflict_key
        if stored.shown is not None and not stands:
            ended.add(stored.shown)
        elif stands and stored.told_at is not None:
            since = now - (REPEAT_AFTER if stored.spent else UNTAKEN_AFTER)
            if stored.told_at <= since:
                due[(item.wg_id, item.epoch, item.tag)] = None
    tasks = list(dict.fromkeys([*reminders_used_up(connection, now=now, links=list(due)), *sorted(ended)]))
    if not tasks:
        return
    if not cast(tuple[bool], connection.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,)).fetchone())[0]:
        return
    attention.refresh_all(connection, tasks, now, effects)


def _told_by_hub(
    connection: Connection, items: list[Item], batch: dict[tuple[str, int, str], Batched], now: datetime
) -> list[Item]:
    """The report's items, each batched conflict of a core pull request that is untold by the kept state but of which
    the hub's own prompt reached a session of the task (`_guarded`) as told by that session at the time of its order
    (module docstring, "Once per conflict"): stored so, it holds whatever becomes of the order, the device or its
    runner. A prompt for another head than the item's (`Item.head`) tells nothing of it. One statement for all of them,
    none for a report without one."""
    asked: list[Conflicting] = []
    for item in items:
        entry = batch.get((item.wg_id, item.epoch, item.tag))
        if entry is None or item.state != "conflict" or item.told_session_id is not None or item.pull is None:
            continue
        scope, stored = entry
        if scope.task_open and stored.told_key != item.conflict_key:
            asked.append((item.wg_id, item.epoch, item.tag, scope.task_id, None, item.head))
    told = {key: found for key, found in _guarded(connection, asked, now).items() if found[0] is not None}
    return [
        item
        if (found := told.get((item.wg_id, item.epoch, item.tag))) is None
        else replace(item, told_session_id=str(found[0]), told_at=found[1])
        for item in items
    ]


def report(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    items: list[Item],
    *,
    now: datetime,
    online_seconds: int,
    effects: Effects,
    counted: list[str] | None = None,
    acted: list[tuple[tuple[UUID, int], list[str]]] | None = None,
    renamed: set[tuple[UUID, UUID]] | None = None,
    moved: list[tuple[str, int, str]] | None = None,
    core_org: str | None = None,
    records: str = RECORDS_OFF,
) -> dict[str, Any]:
    """`POST /v1/device/pr-watch` in one transaction (module docstring, "Report"); `{items}` in the order asked. A new
    conflict, a session told and a session started are audited `pr.conflict`, an order or outcome of auto-merge
    `pr.auto_merge` (its events are appended to `counted`, which the caller counts after the commit, and to `acted`
    with the core pull request of the link, for the coordinator's next step after it); a report that
    only confirms or refreshes a state is the device's metadata and audits nothing (`unchanged`). `renamed` gets the
    organization and workgroup of each link whose auto-merge says something new, also without an event, for the wake
    after the commit (`agent_hub.contexts.linkstates.wake_to_tell`), `moved` each link whose watch row names another
    pull request since (`Named.moved`), which may show another link's `off` from then on. The pull request an
    item of a link of the core organization `core_org` names is kept with its watch (`_named`, module docstring "The
    state from the hub's reader"). `records` is the level of the hub's notice records (`records.kinds.level`), which a
    reminder of a core pull request writes as the guard's notice does. An item of a reminder that is older than what
    the hub keeps of the link changes nothing (`_reminders_taken`)."""
    locked = _lock(connection, view, device, items, now)
    # each link's `untold` at the start, of the workgroups the device reads (no other link is framed)
    before = _untold_all(
        connection, [item for item in items if view.reads_wg(item.wg_id)], now=now, online=online_seconds
    )
    asked, taken = items, _reminders_taken(connection, view, device, items, now)
    items = [item for index, item in enumerate(asked) if index not in taken.stale]
    batch = _batch(connection, view, device, items, locked, now=now, core_org=core_org, moved=moved)
    items = _told_by_hub(connection, items, batch, now)
    # the hub's kept facts, the reasons without facts, the links and the locked auto-merge states of every candidate
    # at once (ADR-1191), not per link: read after the batch stored its watch rows, so a link's `ended` is current for
    # every item of the batch (`automerge.store._current`)
    prefetched = automerge.prefetch(
        connection,
        [(item.wg_id, item.epoch, item.tag) for item in items if item.auto_merge is not None],
        now,
        fresh=frozenset(key for key, entry in batch.items() if entry is not None),
    )
    kept = _kept_notices(connection, items, batch, now)
    answers: list[dict[str, Any]] = []
    framed: list[Framed] = []
    # the report's `pr.conflict`, `pr.auto_merge` and `pr.merge_request` rows are kept and appended together, in their
    # order, at the end of the block (`audit.chain.held`): one read of the chain's head and one insert instead of three
    # statements per row, about 66 rows for a report that stops 22 handed links (ADR-1191). The report holds the audit
    # lock from `_lock` on, so no other row can come between them; an append in between appends the kept rows first.
    reported = [(item, entry[1]) for item in items if (entry := batch.get((item.wg_id, item.epoch, item.tag)))]
    with held(connection):
        audited = _guard_reminded(connection, taken, device, now, records=records)
        for item in items:
            key = (item.wg_id, item.epoch, item.tag)
            if key not in batch:  # item by item (`_batch`)
                answer, events, merged, frame = _one(
                    connection,
                    view,
                    device,
                    item,
                    now=now,
                    online=online_seconds,
                    effects=effects,
                    locked=locked,
                    prefetched=prefetched,
                    core_org=core_org,
                    moved=moved,
                    reported=reported,
                )
            elif (entry := batch[key]) is None:
                answer, events, merged, frame = _not_found(item), [], [], None
            else:
                answer, events, merged, frame = _rest(
                    connection,
                    device,
                    item,
                    entry[0],
                    entry[1],
                    now=now,
                    online=online_seconds,
                    effects=effects,
                    locked=locked,
                    prefetched=prefetched,
                    kept=kept,
                )
            answers.append(answer)
            if frame is not None:
                framed.append(frame)
            audited = audited or bool(events) or bool(merged)
            if counted is not None:
                counted.extend(merged)
            if acted is not None and merged and (core := prefetched.kept.get(key)) is not None:
                acted.append(((core.repo_id, core.number), merged))
    _standstills(connection, reported, taken.shown, now=now, effects=effects)
    _frames(connection, framed, before, now=now, online=online_seconds, effects=effects)
    if renamed is not None:
        renamed |= prefetched.renamed
    if not audited:
        unchanged()
    stored = iter(answers)
    return {
        "items": [_known(item) if index in taken.stale else next(stored) for index, item in enumerate(asked)],
    }


CURRENT_S = 900
"""A stored state other than `merged` (always current) and `checking` (never) counts as current while its `checked_at` -
the report that read it, or the hub's own write of a closed task's link (`reader_ended`) - is at most this old (the
watch reads every two minutes); a state that is not current: see `watches`."""


def watches(
    connection: Connection, wg_id: UUID, links: list[tuple[int, str]], *, now: datetime
) -> dict[tuple[int, str], Any]:
    """The `watch` of each link `(epoch, tag)` of the workgroup that has a report (`GET /v1/workgroups/{wg}/pr-links`,
    the single link read and the involvement answer's `link`): `{state, checked_at, conflict_since, told_at,
    current}`; `told_at` is the time the task's session was told of the current conflict (null when it was not, or
    when the state is not `conflict`). A link whose pull request has an outcome (`pr_link.outcome`, `POST
    /v1/device/pr-outcomes`) shows it as its state: such a link is no longer assigned, so its last report would stay
    behind (a `clean` of a merged pull request). `current` is the hub's decision, on its own clock, whether the state
    may be shown as it is (KONZEPT E-58: a client computes no state rule): `merged` always (it never changes), `clean`,
    `conflict` and `closed` while the report that read them is at most `CURRENT_S` old, `checking` never (it is no
    state yet); a client reads a state that is not current fresh through a device - except that of a link with an
    outcome, which the link row carries itself and no client reads by itself (agent-platform never, the web only on
    a person's "Check again"; contracts/changes/PR-LINKS.md). The age counts from `checked_at`, which for a closed
    task's link `reader_ended` wrote is the time of that write (module docstring, "Closed tasks")."""
    if not links:
        return {}
    rows = connection.execute(
        "SELECT w.epoch, w.tag, COALESCE(l.outcome, w.state), w.checked_at,"
        " CASE WHEN l.outcome IS NULL THEN w.conflict_since END, CASE WHEN l.outcome IS NULL AND w.state = 'conflict'"
        " AND w.told_key = w.conflict_key THEN w.told_at END, w.text_codes, w.text_at"
        " FROM hub.pr_link_watch w JOIN hub.pr_link l"
        # the workgroup as a subquery: the planner cannot take one newer than its statistics for empty and read every
        # watch row of it (`agent_hub.contexts.linkstates._WG`)
        " ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag WHERE w.wg_id = (SELECT %s::uuid)"
        " AND (w.epoch, w.tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))",
        (wg_id, [epoch for epoch, _tag in links], [tag for _epoch, tag in links]),
    ).fetchall()
    oldest = now - timedelta(seconds=CURRENT_S)
    return {
        (row[0], row[1]): {
            "state": row[2],
            "checked_at": format_time(row[3]),
            "conflict_since": None if row[4] is None else format_time(row[4]),
            "told_at": None if row[5] is None else format_time(row[5]),
            "current": row[2] == "merged" or (row[2] != "checking" and row[3] >= oldest),
            # the judgement of the pull request's title and text, once a report judged them ("Pull request text")
            **({} if row[7] is None else {"text": {"codes": list(row[6] or []), "checked_at": format_time(row[7])}}),
        }
        for row in rows
    }


def nonconforming(connection: Connection, wg_id: UUID | str, epoch: int, tag: str) -> tuple[str, ...] | None:
    """The codes of the rules the link's pull request text breaks as its watching device last judged them (module
    docstring, "Pull request text"); empty when it keeps the rule, None while no report judged it. The interface the
    hub's central pull request state (ADR-1137) reads."""
    found = connection.execute(
        "SELECT text_codes, text_at FROM hub.pr_link_watch WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (wg_id, epoch, tag),
    ).fetchone()
    if found is None or found[1] is None:
        return None
    return tuple(found[0] or ())


_COVERED = (
    " LEFT JOIN LATERAL (SELECT true AS tied FROM hub.core_pull_task x WHERE x.repo_id = w.repo_id"
    f" AND x.number = w.number AND x.task_id = {_TASK} LIMIT 1) x ON true"
    " LEFT JOIN hub.core_repo cr ON cr.id = w.repo_id AND cr.unlisted_at IS NULL AND cr.coordinated"
)
"""The listed coordinated core repository of a link's kept pull request, and whether the hub's records tie that pull
request to the watching task (`x`; `_PULL_STATE` without its condition on the reader: one probe of
`core_pull_task_pull` and the primary key of `hub.core_repo` per link that names a pull request, none for another
link), so `_reason` sees a covered link whose name they do not tie (`untied`) and `_reader` whether the reader keeps a
tied one current."""
UNTIED_COLUMN = "cr.id IS NOT NULL AND x.tied IS NULL"
"""The column of `_COVERED` before `READER_COLUMNS` in an `_UNTOLD` row (`_reason`, `row[16]`): the link names a pull
request of a listed coordinated core repository that the hub's records do not tie to the watching task."""
READER_COLUMNS = (
    "cr.id IS NOT NULL AND x.tied IS NOT NULL, cr.reader, cr.reader_reset_at, cr.read_error, cr.read_failure,"
    " cr.read_failure_status, cr.read_failure_words, cr.read_failure_at, cr.read_failure_remaining,"
    " cr.read_failure_reset_at"
)
"""The columns of `_COVERED` an `_UNTOLD` row ends with (`_reader`): whether the link is covered (its pull request of a
listed coordinated core repository is tied to the watching task), then the reader's state of the repository as
`agent_hub.automerge.reads.Read` takes it."""
_UNTOLD = (
    f"SELECT l.wg_id, l.epoch, l.tag, w.state, {_CONFLICT_AT}, w.checked_at, w.reason,"
    f" {_TOLD} IS NOT DISTINCT FROM w.conflict_key, l.created_at, l.sealed IS NOT NULL, n.id, n.state, n.device_id,"
    " EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = n.device_id AND p.disconnected_at IS NULL"
    f" AND p.last_heartbeat_at > %(online)s), {_TASK}, t.org_id, {UNTIED_COLUMN}, {READER_COLUMNS}"
    f" FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id{_WATCHER}"
    f" LEFT JOIN LATERAL ({NEWEST_MAIN.format(task=_TASK)}) n ON true"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    " LEFT JOIN hub.session ts ON ts.id = w.told_session_id"
    f"{_COVERED}"
    f" WHERE {{scope}} AND {_OPEN} AND l.outcome IS NULL AND w.state IS DISTINCT FROM 'merged'"
    " AND w.state IS DISTINCT FROM 'closed'"
)
"""The facts `untold` decides by, per link of an open task (its own or an adopting one, `_WATCHER`) whose pull request
has no outcome and was not reported `merged` or `closed`, with the reader's state of the repository of its covered
pull request (`_COVERED`, `READER_COLUMNS`); `{scope}` narrows the links."""


def _reason(row: tuple[Any, ...]) -> str:
    """Why the link is untold (`HUB_REASONS`, else the device's of `DEVICE_REASONS`): the hub's own rows first - no
    sealed body (no device can open it), no main session of the watching task, that session on no device or on one
    that is not online, that session ended while its conflict waits (a person's stop, a failure a person must change,
    HOT-51 gave up, or the restart for a notice was used: `_may_restart`), the hub's reader does not keep the repository
    of the link's covered pull request current (`reader`, `_reader`: the device reports such a link `checking` with
    `pending` and reads it nowhere, ADR-1316 section 5, so the device's reason would hide the cause), the link names a
    pull request of a covered repository that the hub's records do not tie to the watching task (`untied`: the hub
    serves no state of it, the device reads it nowhere and keeps naming it, so the hub serves it once a record ties
    it) - then the reason of the device's last report, else none reported at all, a conflict not told, or a state not
    read."""
    state, reason, session_state = row[3], row[6], row[11]
    facts = (
        ("unsealed", not row[9]),
        ("no_session", row[10] is None),
        ("unplaced", row[12] is None),
        ("device_away", not row[13]),
        ("session_ended", state == "conflict" and session_state in ENDING),
        ("reader", _reader(row) is not None),
        ("untied", bool(row[16])),
    )
    found = next((name for name, holds in facts if holds), None)
    if found is not None:
        return found
    if reason is not None:
        return cast(str, reason)
    if state is None:
        return "unreported"
    return "untold" if state == "conflict" else "unread"


def _untold(row: tuple[Any, ...], now: datetime) -> dict[str, Any] | None:
    """`{since, basis, reason}` of an `_UNTOLD` row past the bound (`BOUND_S`), None within it: a conflict whose current
    key no session of the watching task was told of, untold since `conflict_at` (its first report, or the first key
    after a told one: newer keys of a conflict nobody was told of keep the time, `_watch`), or a link no report read
    since `checked_at` (a link without any report: since it was linked); `basis` names which of these
    `since` is (`_basis`), so a client shows it and decides nothing (E-58)."""
    if row[3] == "conflict" and row[7]:
        return None
    since = _since(row)
    if since > now - timedelta(seconds=BOUND_S):
        return None
    reason = _reason(row)
    shown: dict[str, Any] = {"since": format_time(since), "basis": _basis(row), "reason": reason}
    if reason == "reader":
        shown["read"] = _reader(row)
    return shown


def _reader(row: tuple[Any, ...]) -> dict[str, Any] | None:
    """Why the hub's reader does not keep the repository of the link's covered pull request current (`READER_COLUMNS`,
    the last ten columns of an `_UNTOLD` row), as `auto_merge_read_detail`: the reader runs without its App or GitHub
    does not let it read the repository (`code`), its guard holds every read (`reset_at`, with the newest failed read),
    or its newest read failed (GitHub's `code`, `status`, `message`, `at`, the points `remaining` and `reset_at`) -
    exactly when `_PULL_STATE` serves the link no state. None for a link the reader does not cover (no pull request
    kept, one the hub's records do not tie to the watching task, a repository not listed or not coordinated) and while
    it keeps the repository current."""
    covered, reader, reset_at, read_error, *failure = row[-10:]
    if not covered or (reader == "ok" and read_error is None and failure[0] is None):
        return None
    return reads.hold(reads.Read(True, True, reader, reset_at, None, read_error, *failure))


UNTOLD_BASES = ("conflict", "read", "linked")
"""What `since` of `untold` is: the time the conflict became untold (`conflict_at`: its first report, or the first key
after one a session was told of), the last report that read the link, or the link's creation (no report at all)."""


def _basis(row: tuple[Any, ...]) -> str:
    """The basis of an `_UNTOLD` row (`UNTOLD_BASES`): `conflict` for a stored conflict, `read` for another stored
    state, `linked` without any report."""
    state = row[3]
    return "conflict" if state == "conflict" else "read" if state is not None else "linked"


def _since(row: tuple[Any, ...]) -> datetime:
    """The time an `_UNTOLD` row counts from, by its basis (`_basis`): `conflict_at`, `checked_at` or the link's
    creation."""
    return cast(datetime, {"conflict": row[4], "read": row[5], "linked": row[8]}[_basis(row)])


def untold(
    connection: Connection, wg_id: UUID, links: list[tuple[int, str]], *, now: datetime, online_seconds: int
) -> dict[tuple[int, str], Any]:
    """`untold` of each link `(epoch, tag)` of the workgroup past the bound (module docstring, "Bound"): `{since,
    basis, reason}` (`_untold`), shown with the link (`GET /v1/workgroups/{wg}/pr-links`, the single link read and the
    involvement answer's `link`); a link within the bound, told, settled or of a closed task is not in the answer -
    except a closed task's link whose named pull request the hub's own read could not read (`_UNREAD`, ADR-1316 D-2),
    shown with the reason `reader` and its cause."""
    if not links:
        return {}
    # `l.tag = ANY(...)` adds nothing to the pairs (every listed tag is one of them) but narrows the links to the listed
    # ones where the planner reads them, before the joins: else a planner that expected one link joined every open link
    # of the workgroup and matched the pairs last (ADR-1191; 800 links for a page of 200 of `GET .../pr-links`)
    scope = (
        "l.wg_id = (SELECT %(wg)s::uuid) AND l.tag = ANY(%(tags)s::text[])"
        " AND (l.epoch, l.tag) IN (SELECT * FROM unnest(%(epochs)s::int[], %(tags)s::text[]))"
    )
    params = {
        "wg": wg_id,
        "epochs": [epoch for epoch, _tag in links],
        "tags": [tag for _epoch, tag in links],
        "online": load.online_after(now, online_seconds),
    }
    found: dict[tuple[int, str], Any] = {}
    for row in connection.execute(_UNTOLD.format(scope=scope), params).fetchall():
        shown = _untold(row, now)
        if shown is not None:
            found[(row[1], row[2])] = shown
    bound = now - timedelta(seconds=BOUND_S)
    for row in connection.execute(_UNREAD.format(scope=scope), {**params, "bound": bound}).fetchall():
        found[(row[1], row[2])] = _unread_shown(row)
    return found


def _unread_shown(row: tuple[Any, ...]) -> dict[str, Any]:
    """`untold` of an `_UNREAD` row: since `_since`, its basis, the reason `reader` and the cause as `read`."""
    return {
        "since": format_time(_since(row)),
        "basis": _basis(row),
        "reason": "reader",
        "read": read_detail(row[16], row[17], row[18]),
    }


def unread_frames(
    connection: Connection, effects: Effects, links: Sequence[tuple[UUID, int, str]], *, now: datetime
) -> None:
    """Queue the `pr_watch` frame of each closed task's link of `links` whose shown cause of a failed read of its named
    pull request (`_UNREAD`) may have appeared, changed or gone (`agent_hub.pulls.linked`, after the commit of the
    read's result): only for a link of a closed task no open task watches, not settled and past the bound - the links
    whose `untold` the list shows from `_UNREAD` - with that `untold`, or none once the read answered."""
    if not links:
        return
    keys = _keys(sorted(set(links)), now)
    scope = f"(l.wg_id, l.epoch, l.tag) IN ({_SCANNED})"
    bound = now - timedelta(seconds=BOUND_S)
    shown: dict[tuple[UUID, UUID], dict[tuple[int, str], Any]] = {}  # by organization and workgroup
    for row in connection.execute(_UNREAD_ANY.format(scope=scope), {**keys, "bound": bound}).fetchall():
        cause = None if row[16] is None else _unread_shown(row)
        shown.setdefault((cast(UUID, row[15]), cast(UUID, row[0])), {})[(row[1], row[2])] = cause
    for (org_id, wg_id), found in shown.items():
        link_frames(connection, effects, org_id, wg_id, list(found), now=now, shown=found)


def read_detail(error: str, at: datetime | None, reset_at: datetime | None) -> dict[str, Any]:
    """The cause of a failed read of a named pull request (`_UNREAD`) in the form of `_reader`
    (`agent_hub.automerge.reads.hold`): `source` hub, GitHub's or the hub's `code`, the time of the read (`at`) and,
    for a hold of the budget, the time it reads again (`reset_at`)."""
    shown = {"source": "hub", "code": error, "at": None if at is None else format_time(at)}
    if reset_at is not None:
        shown["reset_at"] = format_time(reset_at)
    return {key: value for key, value in shown.items() if value is not None}


_SINCE = (
    f"CASE WHEN w.state = 'conflict' THEN {_CONFLICT_AT} WHEN w.state IS NOT NULL THEN w.checked_at"
    " ELSE l.created_at END"
)
"""`_since` in SQL: the time an `_UNTOLD` row counts from, by its basis (`_basis`)."""
READER_HOLDS = reader_rule.READER_HOLDS
"""`agent_hub.pulls.held.READER_HOLDS`, the one rule of what the job `agent_hub.pulls.linked` leaves to the reader: an
older failed read of the job shows no cause for such a pull request."""
_UNREAD_ANY = (
    f"SELECT l.wg_id, l.epoch, l.tag, w.state, {_CONFLICT_AT}, w.checked_at, NULL, NULL, l.created_at, NULL, NULL,"
    " NULL, NULL, NULL, l.task_id, t.org_id, p.read_error, p.tried_at, p.read_reset_at"
    f" FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id{_WATCHER}"
    " JOIN hub.pr_link_pull p ON p.wg_id = l.wg_id AND p.epoch = l.epoch AND p.tag = l.tag"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    f" WHERE {{scope}} AND NOT ({_OPEN}) AND l.outcome IS NULL AND w.state IS DISTINCT FROM 'merged'"
    f" AND w.state IS DISTINCT FROM 'closed' AND {_SINCE} <= %(bound)s"
)
"""The named links of a closed task that no open task watches (ADR-1316 D-2, `agent_hub.pulls.linked`), not settled,
past the bound, in the columns of an `_UNTOLD` row that `_since`, `_basis` and `untold_link` read (the wait for a
device's report is no fact of them: those columns are null), with the hub's newest read of the named pull request
(`read_error`, `tried_at`, `read_reset_at`, the columns 16 to 18); `{scope}` narrows the links."""
_UNREAD = _UNREAD_ANY + f" AND p.read_error IS NOT NULL AND NOT {READER_HOLDS}"
"""The links of `_UNREAD_ANY` whose named pull request the hub's own newest read could not read, unless the reader holds
it current again (`READER_HOLDS`: its state is the reader's, an older failed read of the job is no cause)
(`hub.pr_link_pull.read_error`: GitHub refused it, the installation does not reach it, the answer had another form, or
a hold of the budget kept it): shown with `untold` as a core link whose reader does not keep its repository current is
(`reason` `reader`, `read` its cause, `_reader`), since `_SINCE`; audited and framed by the bound's pass
(`untold_scan`, `untold_link`) as a core link is."""


TASKS_SCOPE = (
    "l.wg_id IN (SELECT wg_id FROM hub.task WHERE id = ANY(%(tasks)s::uuid[]))"
    f" AND l.wg_id = (SELECT wg_id FROM hub.task WHERE id = {_TASK}) AND {_TASK} = ANY(%(tasks)s::uuid[])"
    " AND w.state = 'conflict'"
)
"""The scope of `_UNTOLD` for `tasks_untold`: the links in a stored conflict that the tasks `%(tasks)s` watch, read only
in each task's own workgroup (its timing: docs/platform/hub-call-inventory.md, V36)."""


def tasks_untold(connection: Connection, task_ids: Sequence[UUID | str], *, now: datetime) -> set[UUID]:
    """The tasks of `task_ids` of which a link they watch (their own or one they adopted) is in a stored `conflict`
    past the bound (`_untold`), in one query for all of them (ADR-1191; `agent_hub.attention.store.refresh_all`): the
    input of a task's attention record `blocked/conflict_untold` (`agent_hub.attention.derive`, rule 6), which names a
    merge conflict. A link no report read past the bound - never reported, `checking`, or a `clean` read that is old -
    claims no conflict: it is `untold` with its reason on the link (`untold`) and audited (`untold_link`), and leaves
    the task's record as it is. Whether a device is online decides only the reason, not this; the scope reads only each
    task's links in a conflict of its own workgroup, never every link of a workgroup."""
    return tasks_untold_sent(connection, task_ids, now=now)()


def tasks_untold_sent(
    connection: Connection, task_ids: Sequence[UUID | str], *, now: datetime
) -> Callable[[], set[UUID]]:
    """`tasks_untold` with its statement sent now and its answer read by the returned function: in a pipeline the
    caller sends further statements before it waits for this one (`agent_hub.attention.store.read_inputs_all`)."""
    tasks = [UUID(str(task_id)) for task_id in task_ids]
    sent = connection.execute(_UNTOLD.format(scope=TASKS_SCOPE), {"tasks": tasks, "online": now})
    return lambda: {cast(UUID, row[14]) for row in sent.fetchall() if _untold(row, now) is not None}


UNTOLD_EVENT = "untold"
"""The `pr.conflict` event of a link past the bound (`untold_link`), with its `reason`."""
_AUDITED = (
    "SELECT c.n FROM unnest(%s::uuid[], %s::text[], %s::int[], %s::text[], %s::timestamptz[]) WITH ORDINALITY"
    " AS c(task_id, tag, epoch, reason, since, n) WHERE EXISTS (SELECT 1 FROM hub.audit a WHERE a.task_id = c.task_id"
    " AND a.action = %s AND a.target_id = c.tag AND a.at >= c.since AND a.detail ->> 'event' = %s"
    " AND a.detail ->> 'reason' = c.reason AND (a.detail ->> 'epoch')::int = c.epoch)"
)
"""The positions (from 1) of the candidates `(task, tag, epoch, reason, since)` that were audited with their reason
since the time they count from, under the audit lock (`untold_link`: one candidate, its link)."""


def _refresh_tasks(connection: Connection, conflicted: set[UUID]) -> list[UUID]:
    """The tasks whose attention record a pass (`untold_scan`) derives again, from the stored state alone (review 2):
    those whose record is `blocked/conflict_untold` (it may have ended), and the idle tasks among `conflicted` - the
    watching tasks of a link in a stored conflict past the bound - whose record is not (yet) that. A refresh that
    failed in one pass (an exception, a restart) is so made up by the next; a task whose record stays another one by a
    rule before rule 6 is derived again in every pass, which changes nothing."""
    found = connection.execute(
        "SELECT a.task_id FROM hub.task_attention a WHERE a.category = 'blocked' AND a.reason = 'conflict_untold'"
        " UNION SELECT t.id FROM hub.task t LEFT JOIN hub.task_attention a ON a.task_id = t.id"
        " WHERE t.id = ANY(%s) AND t.state = 'idle'"
        " AND (a.task_id IS NULL OR a.category <> 'blocked' OR a.reason <> 'conflict_untold') ORDER BY 1",
        (sorted(conflicted, key=str),),
    ).fetchall()
    return [cast(UUID, row[0]) for row in found]


def _lock_audit(connection: Connection) -> None:
    """The audit lock of `untold_link`, taken after the pass's scan (a seam the tests use to commit a report in
    between)."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))


_SCANNED = "SELECT * FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[])"


def _keys(links: list[tuple[UUID, int, str]], online: datetime) -> dict[str, Any]:
    """The parameters of `_SCANNED` for the links `(wg, epoch, tag)`, with the online time of `_UNTOLD`."""
    return {
        "wgs": [key[0] for key in links],
        "epochs": [key[1] for key in links],
        "tags": [key[2] for key in links],
        "online": online,
    }


def _reread(
    connection: Connection, scanned: list[tuple[UUID, int, str]], *, now: datetime, online: datetime
) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    """The links the scan of a pass named (`untold_scan`; `untold_link` names one), read again under the audit lock with
    their `hub.pr_link` rows held `FOR UPDATE SKIP LOCKED` in key order: `(row, untold)` of those still past the bound,
    in the order of the links.

    Every writer of a link's watch row holds a lock on the link's row first: a report takes `FOR KEY SHARE` on the
    rows of all its links before anything else (`_lock`), also a first report that inserts the watch row of a link
    never reported, and `contexts.store.link_pr` (`forget_task`) and `pr unlink` (the row's cascade) lock the link's
    row. `FOR UPDATE` conflicts with each of these, so a link a writer holds right now is left out - neither audited
    nor framed - and the next pass, a minute later, takes it; a writer that comes after the lock waits for the commit
    of the link's transaction (`untold_link`), and its frame follows the pass's. The pass never waits for a row: a
    report without a conflict item does not begin with the audit lock, locks its links' rows and may want it after them,
    so waiting would deadlock. The writers that update a link's row (`POST /v1/device/pr-outcomes`,
    `completion.settle_watched`, `link_pr`, `pr unlink`, auto-merge's `set_link`) wait at most for the commit of the
    link's transaction: none of them can hold the audit lock while the pass holds it, and the pass takes no other lock
    after it."""
    keys = _keys(scanned, online)
    taken = [
        (row[0], row[1], row[2])
        for row in connection.execute(
            f"SELECT wg_id, epoch, tag FROM hub.pr_link WHERE (wg_id, epoch, tag) IN ({_SCANNED})"
            ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE SKIP LOCKED',
            keys,
        ).fetchall()
    ]
    if not taken:
        return []
    keys = _keys(taken, online)
    scope = f"(l.wg_id, l.epoch, l.tag) IN ({_SCANNED})"
    rows = connection.execute(_UNTOLD.format(scope=scope), keys).fetchall()
    fresh = [(row, shown) for row in rows if (shown := _untold(row, now)) is not None]
    fresh += _unread_rows(connection, scope, keys, now)
    return sorted(fresh, key=lambda found: (str(found[0][0]), found[0][1], found[0][2]))


def _unread_rows(
    connection: Connection, scope: str, params: dict[str, Any], now: datetime
) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    """`(row, untold)` of the `_UNREAD` links in `scope` (a closed task's link whose named pull request the hub's own
    read could not read, past the bound): the bound's pass audits and frames them as a core link's reader cause."""
    bound = now - timedelta(seconds=BOUND_S)
    rows = connection.execute(_UNREAD.format(scope=scope), {**params, "bound": bound}).fetchall()
    return [(row, _unread_shown(row)) for row in rows]


def untold_scan(
    connection: Connection, *, now: datetime, online_seconds: int
) -> tuple[list[tuple[UUID, int, str]], list[UUID]]:
    """The scan of one pass of the job `contexts.pr_watch_untold` (module docstring, "Bound") over every link of an
    open task and every closed task's link of `_UNREAD`, in a transaction of its own that locks nothing: the links
    past the bound in key order, each audited then in a transaction of its own (`untold_link`), and the tasks whose
    attention record to derive again, chosen from the stored state in every pass (`_refresh_tasks`), so a refresh that
    failed in an earlier pass is made up.

    A link whose reason the scan finds audited already since the time it counts from (`_audited`, one statement for
    all of them) is left out: `untold_link` would lock its row, find the same audit and write nothing, so each such
    link cost a write transaction with a durable commit of its own and nothing else (ADR-1191 section 4; develop
    82805c81 measured 403 such commits in every pass after the first over 401 links). Audit rows are never changed
    or removed, so a link found audited stays audited for that reason and time; a report that changes the link after
    the scan is taken by the next pass, as one that commits right after the link's transaction would be. A link not
    found audited is decided under the audit lock and its row's lock as before."""
    online = load.online_after(now, online_seconds)
    past = [
        (row, shown)
        for row in connection.execute(_UNTOLD.format(scope="TRUE"), {"online": online})
        if (shown := _untold(row, now)) is not None
    ]
    tasks = _refresh_tasks(connection, {cast(UUID, row[14]) for row, _shown in past if row[3] == "conflict"})
    # a closed task's link whose named pull request the hub's own read could not read (ADR-1316 D-2): audited and
    # framed as a core link's reader cause; it refreshes no task (a closed task has no attention record of it)
    past += _unread_rows(connection, "TRUE", {}, now)
    audited = _audited(connection, past)
    links = {(row[0], row[1], row[2]) for n, (row, _shown) in enumerate(past, 1) if n not in audited}
    return sorted(links), tasks


_LAST_AUDITED = (
    "SELECT l.task_id, l.target_id, (a.detail ->> 'epoch')::int, a.detail ->> 'reason', max(a.at)"
    " FROM unnest(%s::uuid[], %s::text[]) AS l(task_id, target_id)"
    " CROSS JOIN LATERAL (SELECT detail, at FROM hub.audit WHERE task_id = l.task_id AND target_id = l.target_id"
    f" AND action = '{AUDIT}' AND detail ->> 'event' = '{UNTOLD_EVENT}' OFFSET 0) a GROUP BY 1, 2, 3, 4"
)
"""The newest `untold` audit of each link and reason of the scan's links (`_audited`), grouped: for each scanned pair of
task and link one lookup of both columns in the partial index `audit_untold` (migration `20261219012054_audit_untold`,
only `pr.conflict` rows of the event `untold`; the action and the event are literals, so every plan can take it). The
lateral subquery with `OFFSET 0` is not pulled up into a join, so the plan stays one lookup per pair whatever the
planner estimates and in a custom and a generic plan alike, and the time grows with the scanned links and their untold
audits alone. A join of the pairs with the index scanned the whole index once its estimate was off (1.9 to 6.0 s with
1,500,000 untold audits of other tasks); `task_id = ANY(...) AND target_id = ANY(...)` left the links to a filter
that a generic plan compares element by element (Review 2 of #1725: 153.5 to 157.4 ms over 2,001 links from the
eleventh execution of a connection on). Without that index the read went through every audit row of the scanned tasks
(164.8 to 176.6 ms with 741,202 rows on one task) or of their organization (880 to 1,563 ms with 3,000,000 rows of
other tasks of it), and one `_AUDITED` for all candidates could run as a nested loop of candidates times audits (100.1
and 103.8 ms over 2,001 links): the reviews of #1725."""


def _audited(connection: Connection, candidates: list[tuple[tuple[Any, ...], dict[str, Any]]]) -> set[int]:
    """The positions (from 1) of the candidates `(row, untold)` of a scan whose reason was audited since the time they
    count from - the decision of `_AUDITED`, from `_LAST_AUDITED`; none for no candidate."""
    if not candidates:
        return set()
    links = sorted({(str(row[14]), row[2]) for row, _shown in candidates})
    tasks, tags = [task for task, _tag in links], [tag for _task, tag in links]
    newest = {
        (str(task), tag, epoch, reason): at
        for task, tag, epoch, reason, at in connection.execute(_LAST_AUDITED, (tasks, tags))
    }
    found = set()
    for n, (row, shown) in enumerate(candidates, 1):
        at = newest.get((str(row[14]), row[2], row[1], shown["reason"]))
        if at is not None and at >= _since(row):
            found.add(n)
    return found


def untold_link(
    connection: Connection, link: tuple[UUID, int, str], *, now: datetime, online_seconds: int, effects: Effects
) -> UUID | None:
    """One link `(wg, epoch, tag)` of `untold_scan` in a transaction of its own: the task it audited, None when it
    audited nothing. A link still past the bound is audited `pr.conflict {epoch, event: untold, reason}` on its
    watching task (actor the hub, target the link) once per reason since the time it counts from (`_since`), so its
    task and owner see why no session was told, and since when; it gets its `pr_watch` frame (`_send`, `effects`, sent
    after the commit), so an open page shows the reason as the bound passes. The hub tells no session itself: it cannot
    read the notice.

    Under the audit lock the link's `hub.pr_link` row is held `FOR UPDATE SKIP LOCKED` and the link is read again
    (`_reread`: `_UNTOLD` for just this key, then its `watch`). Every report locks its links' rows first, also the first
    report of a link never reported, which has no watch row yet: a report that committed after the scan is seen by the
    re-read, a report in flight makes the pass leave the link to the next pass (one minute later), and a report that
    comes after the lock waits for this transaction's commit, so its frame follows the pass's. So the pass never audits
    `untold` after `told` and never sends a frame with a reason after the frame of a report that cleared it, and never
    waits for a row (`_reread`). The audit lock is taken before the row, so a report never waits for the pass's wait
    for the audit lock; and as each link commits on its own, a report waits at most for this one link's re-read, audit
    and commit, never for the other links of the pass (ADR-1191: #1656 measured a report's `FOR KEY SHARE` at 2,994.9
    ms behind a pass that held every link's row to its end). One query (`_AUDITED`) finds whether the link was audited
    already; the check stays exact because the lock is held from that query to the commit, so a concurrent pass sees
    the audit."""
    online = load.online_after(now, online_seconds)
    _lock_audit(connection)
    candidates = _reread(connection, [link], now=now, online=online)
    if not candidates:
        return None
    [(row, shown)] = candidates
    task_id, reason = cast(UUID, row[14]), shown["reason"]
    columns = ([task_id], [row[2]], [row[1]], [reason], [_since(row)])
    if connection.execute(_AUDITED, (*columns, AUDIT, UNTOLD_EVENT)).fetchall():
        return None
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT,
            result="ok",
            org_id=cast(UUID, row[15]),
            wg_id=cast(UUID, row[0]),
            task_id=task_id,
            session_id=cast(UUID | None, row[10]),
            target_kind="pr_link",
            target_id=row[2],
            detail={"epoch": row[1], "event": UNTOLD_EVENT, "reason": reason},
        ),
    )
    kept = watches(connection, cast(UUID, row[0]), [(row[1], row[2])], now=now).get((row[1], row[2]))
    _send(effects, cast(UUID, row[15]), (str(row[0]), row[1], row[2]), kept, shown)
    return task_id
