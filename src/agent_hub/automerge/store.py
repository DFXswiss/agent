"""The records and the decisions of auto-merge (ADR-695 section 10; 02-data-model.md section 2.4, 03-api.md sections
4.5, 4.6 and 6.1).

The hub decides and its merge executor merges (ADR-820, ADR-1660); the watching device carries out only the answer's
`ready` and `dispatch` and merges nothing (WP-29a, RG-04): nothing here reads GitHub.

- **Records.** `hub.auto_merge_release` is the workgroup switch with the merge account (`set_release`, an admin of the
  organization; without a row the switch is on and names no merge account - owner decision of 2026-12-14, below - so
  such a workgroup shows `no_merge_account`). `hub.pr_link_auto_merge` is the setting of one link - `on`, `off` or
  `inherit` (the default without a row) - with its extra conditions (`set_link`, a writer or an admin).
  `hub.auto_merge_state` is the hub's decision (`decide`). No row is ever deleted by this module (rule E-66); the rows
  of a link go with the link.
- **Candidate** (`Link.candidate`): every link a person did not set `off` - `on`, or `inherit` with or without the
  working mode `auto_merge` of its task (owner decision of 2026-12-14, "merge by default": "du musst sicherstellen dass
  das vom agent hub gemacht wird, wenn du es machen musst ist es ein bug!"); the workgroup switch is on and names a
  merge account that is still a company GitHub record of the organization enabled for the workgroup (ADR-681); the
  task is open; the pull request has no outcome; and the hub has not ended auto-merge of the link (`merged`, or
  `stopped` at the head the pull request still has: a new head is decided anew, `Link.moved`). Only a candidate's
  assignment item, and that of a link whose outcome is pending, carries `auto_merge` (`assignments`). The workgroup
  switch is an emergency stop; the setting `off` of one link is the explicit opt-out.
- **Classes** (ADR-695 addendum of 2026-12-14, ADR-1276, rule of the owner of 2026-12-15 and its correction of
  2026-12-16): only a head in a class of its repository merges automatically (`conditions.CLASSES`: tests only and the
  Markdown records of tests, a bug fix, and a feature behind a switch that stays off on staging and production),
  whatever wants the link. The class is the one the hub's own facts carry (ADR-1316 P5: `hubfacts.head_class`, from
  the trusted `.github/auto-merge.json` and the changed paths, or the class the pull request declares, which the hub
  checks itself, `declared`), for every link; no device reads a class or a fact any more (rule E-88). A head in no
  class waits `not_eligible` (`conditions.first_missing`) with its `class_reason` (`conditions.class_reason`:
  `no_class`, or why a declared class does not hold; for kept facts without a class `unread` for a link left `inherit`
  and `not_asked` for a link set `on` or of a task with the mode), stored with the state (`State.class_reason`), shown
  on the link only while it waits so (`view`) and audited, so everybody sees why it does not merge; a person merges
  it. The class is audited (`change_class` of the rows decided on the head); since WP-29a no order to a device names
  it, as no device merges. `classed` records that the row was
  decided for a link whose setting is `inherit` while its task's mode is off. Since ADR-1316 P5 a link set `on` or of
  a task with the mode is decided by its class as well (ADR-1276 addendum of 2026-12-16).
- **Merge orders** (ADR-1433, `agent_hub.automerge.orders`): a person's central order covers a link (`Link.merge_order`,
  read with the link, `orders.COVERING`); such a link needs no class (`Conditions.merge_order`): the hub judges no kind
  of change and decides it on every other condition as any candidate. The link shows the order (`view`, `merge_order`)
  and every `pr.auto_merge` row of it names the order in place of the class (`_audit`).
- **Only an admin's** (`not_admin`, the owner's decision of 2026-12-26, `agent_hub.automerge.admins`): a pull request
  whose creating task belongs to no admin of the organization is neither merged nor marked ready by the hub itself, also
  with the setting `on`, the working mode `auto_merge` or a class; an admin's merge order that covers the link lifts it.
  Its light checks are started and its red checks told as for any other, and its task is told once per head when nothing
  else holds it (`conditions.author_alone`).
- **An owner's at once** (the owner's decision of 2026-12-28, `agent_hub.automerge.owners`): a pull request of a person
  the organization names for it needs no class and no admin, and a protected path holds it no more; every other
  condition, a link set `off`, a draft hold, the two holds, a link's conditions and the freeze hold it as any other.
- **Every finished pull request** (switch `hub_self_merge`, `agent_hub.automerge.selfmerge`): while it is on no link
  needs a class (`Conditions.self_merge`), the class stays in the audit as information, and a draft is marked ready at
  once, also while a session still works; the hub's own pass keeps that Ready as well (`agent_hub.automerge.hubdecide`).
  Where Review 2 follows the merge (`selfmerge.review2_after`, `_of_pull`), a clean Review 1 and the green checks are
  enough while no review of the head has recorded a merge blocker (owner decision of 2026-12-27).
- **Finished** (owner decision of 2026-12-14): every assignment carries `finished` true, and the hub's own facts
  (`hubfacts.build`, ADR-1316 P5) carry the facts of the owner's rule besides those of ADR-695 section 10:
  `head_release`, `review1`, `guard_source`, `migration_files`, `wording`, `merge_methods`, `light_missing` and
  `red_checks` (`conditions`); kept facts without one fail closed on it. The hub orders the merge with the method
  `conditions.method_of` chooses (`method`, kept with the attempt), and - once per head (`dispatched`) - the start of
  the light checks of a head that has none (`dispatch`, `conditions.dispatch_wanted`): the answer names the head key
  and the CI gate's workflow (`DISPATCH_WORKFLOW`), and the device starts it with the merge account. While the review
  records decide for the pull request (switch `records_decide`, in its scope) no start is ordered and nothing of the
  head is spent: the gate reads the Review 1 comment and would start nothing, and the hub's flow starts the light
  checks on the Review 1 record (`agent_hub.prflow`).
- **Ready** (owner decision of 2026-12-14): a finished pull request often stays a draft (#1195), and a draft is never
  merged. When the only condition a candidate misses is that it is a draft - no person's draft hold, both reviews
  clean, no red check but the verdicts on A38, and every other condition holds but those only its checks or GitHub's
  ready state can bring (`conditions.ready_wanted`) - the hub marks it ready for review itself once per head
  (`readied`): it records its own `ready` intent of the mode `hub`, which its writer carries out (`_readied`,
  `agent_hub.prflow.ready`, WP-29b of ADR-1932; no device is ordered, the answer's `ready` stays null), audits
  `readied` and tells the task. Where the hub cannot write for the organization now, a runner of version
  `policy.GATE_WORK_MINIMUM` (7) or later that did not announce `ready.hub` gets the order with the head key as before
  (it judges it with its own rule, which takes the hub's Review 2 model; `orders_ready`), and one that announced it, or
  a runner below that version or of an unknown version (ADR-1932, amendment of 2026-12-22 point 3: no gate work),
  keeps the head readied and has `not_ready` with `WRITER_UNAVAILABLE` audited once per head - a person marks it ready,
  and the hub writes it once it can; otherwise, when the hub cannot record it (no open draft at that head, a refusal
  of the hub's Ready rule, the bound of `readying.MAX_ATTEMPTS` per head reached) it forgets the Ready and wants it
  again on the next report. A hub Ready that ended without the write is told (`not_ready`) and wanted again, the one
  that reaches the bound told with the reason `stopped`; a readied head without any hub Ready (an older hub's device
  order, or no writer then) is wanted again once the hub can write (`_ready_failed`). A pull request no longer a draft
  then gets its light checks started as above (`dispatch`), and is merged once they pass.
- **Told** (`tell`, ADR-695 section 10 point 8): the answer names what the task is told by the device - `merged` once
  the hub took the merge, `refused` and `stopped` with the refusal's code, `readied` when it had a draft marked ready,
  and `waiting` with the reason when a head whose reviews are clean (`review1` and `review2` clean, ADR-1153) cannot
  be merged for a reason a person or the session must act on (`TOLD`; `checks`, `guard` and `migrations` only with
  `failure`), once per head and reason (`told_key`, kept apart from the reason: a reason may become one to tell while
  it stays, for example a pending check that fails) - never while a required light workflow has no run on the
  head and no check but the verdicts on A38 failed (`light_missing`, `red_checks`: the hub has the light checks started
  or waits for them), nor `checks` or the gate's verdict while a check still runs and none failed
  (`checks_running`: the gate holds the head until they end), neither a required workflow nor a check that ended
  skipped or neutral (`workflow_red`, which `red_checks` does not count). While the lists of checks or the workflow
  runs did not read and nothing that did is a failure (the fact `checks_unread`), `checks` or the gate's verdict is told
  as the reason `UNREAD` instead, which says that nobody knows whether a check is red: once per head for both, never
  after `checks` or `guard` was told for it, and under a key of its own, so a failure found later is still told. A
  verdict of the gate that names a reason of its own stays `guard` also then (the fact `guard_refused`).
  Another thing is a reason that is withheld (`_withheld`): `checks`, `guard` or `migrations` is `failure` for something
  that may prove harmless - a check that may be of an ignored or a deleted workflow, or a gate rule, the gate's verdict,
  the migrations or an ignored row that did not read (the list in `checks_unread`, `migrations_unread`). It is
  told as `UNREAD` too, but this may be a failure for good: from the first report `WITHHELD_S` after the first one that
  held something of the head back (`State.withheld`, which only a new head begins anew) the reason is told in its own
  name, by the same memory of the last reason told (`was_told`), whether `UNREAD` was told or not. Facts a build of an
  earlier release kept do not say whether a failure is withheld, so it is held back in silence until the next build or
  that time (`tell_judged`).
  The link goes on showing `checks`, `guard` or `migrations`. An outcome names the head of its attempt, a waiting reason
  the head of the report's facts. The device hands the notice to the link's live session; the hub never sees its text. A
  closed task is told nothing. A reason of `FILE_HOLDS` is told only to a device that announced `hold.files`; until then
  it is not marked told. A device that did not announce `notice.checks_unread` is told the reason the link shows for
  `UNREAD`: under the key of `UNREAD` where checks did not read, under its own where it is withheld.
- **Outcome pending** (`Link.outcome_pending`, `OUTCOME_PENDING`): the hub ordered an attempt (`merging`) whose outcome
  it has not taken: one the executor carries out (`Link.handed`), or one a hub before WP-29a ordered a device to carry
  out right after the report that ordered it. For the latter `POST /v1/device/pr-outcomes`, the
  closing of the task (ADR-387), a person's setting of the link (below), a session's `off`, a change of the task's mode
  or of the workgroup's switch or merge account may come before its next report: such a link stays assigned
  (`agent_hub.contexts.watch`) - also with an outcome, a merged watch state, a closed task, nothing that wants it, the
  switch off or no valid merge account - only so the device can report the outcome it stored; its report is taken and
  its state shown as `merging` until then. The outcome is decided as always, but a link that is no candidate gets no
  new order.
- **A person's setting** (`set_link`, `restarts`) on a link whose outcome is pending keeps the attempt for the report
  only (`State.restarted`): the attempt is never ordered again, also when the link is still a candidate. Its outcome is
  taken when reported - `merged` ends auto-merge of the link (audit and metric); a refusal or an outdated attempt is
  audited and then the link starts afresh as the person's setting asks (`waiting`, no refusals, no facts of an
  attempt), and a candidate is decided on the same report's facts, with a new attempt ID.
- **Carried out** (WP-29a, RG-04, the owner's rule of 2026-12-21, ADR-1932): the hub orders no device to merge; the
  assignment's and the answer's `attempt` are always null (the field stays for runners before WP-29a). For a link
  whose outcome is pending on a device - an attempt a hub before WP-29a ordered - `pending_attempt` names only the
  attempt's ID, for the report: the device never carries it out, reports the outcome it stored for it, and records an
  attempt it has no row for as `outdated` (it never began it, so it never will), which ends the pending state like any
  `outdated`, and a later candidate gets a new attempt. `identity_id` names the merge account only while the workgroup
  holds nothing (`Link.blocker` None), else it is null (the device then reads nothing). A link the device cannot open
  (it holds no record of the link's session, or no key of its epoch) is reported `checking` and never carries anything
  out; the attempt its assignment names (`attempt` or `pending_attempt`) is reported as a pending one - the stored
  outcome, or `outdated` written for an attempt without a row - so the link leaves `merging` like any other. The one
  case the device cannot settle at once: a row without an outcome (its daemon stopped during the merge call) is
  settled from the pull request with the merge account (`agent_runner.github.automerge.outcome_of`), so while
  `identity_id` is null, or while the device cannot open the link, it is not reported - the link stays `merging` and
  assigned until the account is valid again and the device opens the link, and nothing merges meanwhile.
- **Executed by the hub** (ADR-1660 section 3, `merging.policy.hands_over`): while the hub runs its executor with
  DFX Agent's one App, an attempt ordered for a pull request of a repository in its organization's authorized scope
  (`hubfacts.Kept.in_scope`, the scope `merging.requests` admits) goes
  into the executor's queue (`merging.requests.enqueue_automatic`, origin `auto_merge`, or `merge_order` under a
  person's order, keyed `auto-<attempt>`); it is the only way an attempt goes (WP-29a, RG-04). An attempt the hub
  cannot hand over is taken back and the link waits with the reason (`_not_handed`, `conditions.HAND_OVER`):
  `executor_unavailable` while the hub does not hand over at all or its merge writer cannot write for the link's
  organization now, `out_of_scope` for a repository outside the organization's authorized scope, and
  `constraints_unjudged` for a workgroup whose own merge constraints the executor cannot pass, with the cause and its
  repair as the state's detail (`_cause`, `mergepolicy.kept`) unless its settings themselves leave the merge to a
  person; the event `waiting` is audited when the head, the reason or the cause is new (the cause as `code`), and the
  link is decided again at its next report. The answer names no
  attempt, and the link's
  assignment neither an attempt nor a pending one (`Link.handed`). At the link's next report the executor's request is
  its outcome (`_executed`): `merged`; `outdated` after a stop that refuses nothing about the head, after it gave
  way to the merge a person asked for (`merging.requests.SUPERSEDED`), after the hub's own merge of the base made a
  new head (`_BASE_TAKEN`; the old one is not ordered again), or after attempts GitHub gave no clear answer to;
  `refused`
  (`rights_denied`) only for a refusal of exactly the head and a person's cancel; `outdated` counted as unclear for
  every other end of the hub's side; the end of a request the hub stopped is its own stop, `outdated`. A
  freeze, any other live request on the pull request (a person's, another workgroup's, or one of the hub's own that is
  still being let go or comes from another path), and a pull request whose lock the report cannot take within
  `HAND_OVER_LOCK_TIMEOUT` (the report holds the audit lock; once per report, the report's later hand-overs then
  wait for nothing), as does every ordered link beyond the report's first `HAND_OVERS_PER_REPORT` hand-overs, order
  nothing that round and count nothing: the link is decided again at its next report. Any
  other refusal of the hub's own queue (facts that moved) is counted as unclear; nothing is ever handed to a device
  instead. Whether the workgroup's own merge constraints are ones the executor can pass (ADR-1316 D-7,
  `mergepolicy.constraints.judged`: none kept for the newest settings event, disputed ones, passed verdicts or
  separate duties asked for) is decided per link and read once per report for every workgroup of its links
  (`_judged`, `Prefetched.judged`); whether the hub's merge writer can write for the link's organization now
  (`_writable`, `merging.policy.hand_over_orgs`: the shared provider's organization while it is ready) is read from
  memory once per report. A link handed over before its workgroup stopped being judged (a new settings event not yet
  published, a dispute, passed verdicts or separate duties) or before its organization's writer went is stopped like
  one whose hand-over ended (`_stopped`): `outdated`, nothing counted against the head, and the link is decided again
  and waits with its reason (`_not_handed`). Such a stop ends at once only a request never written
  (`_STOP_QUEUED`: `queued`, not in a merge queue, no attempt); a written one is only marked (`_STOP_LIVE`), and its
  link stays `merging` until the executor lets it go or GitHub reports the merge from its queue - for an organization
  the writer cannot write for, only once the provider is ready for it again, since the executor claims nothing of it
  meanwhile.
- **Settled** (`settled`, `POST /v1/device/auto-merge-attempts`): the device keeps a task's attempt rows until the hub
  no longer awaits them (the wipe's gate `auto_merge`, `agent_runner.taskwipe.wipe`). A row is marked reported when the
  answer of the report that carried its outcome took it, or when the hub answers that no link is `merging` with its
  attempt any more - the hub took the outcome (an answer that was lost) or the link waits for it no more (removed) - so
  a row of a link the hub no longer assigns to the device (no auto-merge any more, the task's newest main session on
  another device, the link removed) gets an end the hub decides.
- **Decision** on a report (`decide`, inside `POST /v1/device/pr-watch`): the outcome of the open attempt first -
  `merged` ends auto-merge of the link, also the `merged` outcome of an attempt the hub ordered for the link but no
  longer awaits (the attempt it last ordered, `State.ordered`, read with the locked row and never from the audit),
  because every merge writes its audit row `merged` (`_merged`); `refused` counts against the head
  (`refusals`; after `MAX_REFUSALS` refusals of one head the state is `stopped`) - except the executor's refusal for
  the missing permission `workflows`, which says something about the installation (`Outcome.workflows`) -, and the
  hub orders again only on new facts - that refusal, where the hub watches its grant (`Outcome.lacking`), only on a
  new head or the grant (`LACKING_FACTS`); `outdated`
  drops the attempt and the hub decides again on the facts of the same report (after its own merge of the base only on
  new ones, `Outcome.base_taken`). Then, for a
  candidate without an open attempt: no facts -> `waiting` with the reason that says why ("Without facts");
  the first missing condition (`conditions.first_missing`) -> `waiting` with
  it, audited as the event `waiting` whenever the head or that condition is new (the task learns why the merge waits;
  a report in between that could not be read repeats it); none missing and the facts differ from those of the last
  ordered attempt -> a new attempt (`merging`), which goes to the hub's merge executor at once, or the link waits with
  the reason it cannot (`_not_handed`); it never goes to a device (WP-29a). A link the workgroup
  holds (`workgroup_off`, `no_merge_account`) is no candidate, is not reported by the device and gets no event: its
  reason is only shown (`views`). A new head resets the refusals. While an attempt is open, a report without its
  outcome changes nothing: the executor's attempt settles from its request (`_executed`), and an attempt a device
  holds from a hub before WP-29a is named by its ID only (`pending_attempt`) until the device reports it.
- **Without facts** (ADR-1316 P5; incident of 2026-12-15, when ten finished pull requests waited `unread` without a
  word why): a report of a candidate without facts is decided with the reason `agent_hub.automerge.reads.reason_of`
  names from the hub's own records of the link's pull request - `read_throttled`, `read_failed`, `not_tied`,
  `not_core` or `not_read_yet` - and its detail (`State.detail`, `hub.auto_merge_state.reason_detail`: GitHub's code,
  status and message, the reset and the remaining points of the reader's budget, the source of a failed read). It is
  audited as the event `waiting` with the detail, flat and without GitHub's message (`READ_AUDIT`, `read_<name>`),
  whenever the reason or its detail changed, and shown with the link (`detail`, absent where there is none, so a
  client before ADR-1316 P5 still reads every other link). The answer's `tell` names it once per new reason (with
  `detail`; not by `told_key`, which needs a head); no device writes a notice of it - a device ignores a waiting
  reason it has no text for, and the hub-written notice of ADR-1316 P4 tells the session. The `read_error` an older
  runner reports (why its own read of the facts failed) is ignored like its facts: the hub builds the facts, so a
  device's read is no cause. Every other reason but `constraints_unjudged` carries no detail. `unread` is never decided
  any more; a row a previous hub wrote keeps it until the link is decided again.
- **Shown** (`views`): the `auto_merge` of every link answer - the setting and conditions, whether the link is a
  candidate (`effective`), and the state with its reason: a link that the workgroup switch or a missing merge account
  holds shows `waiting` with `workgroup_off` or `no_merge_account`; a link nothing wants any more (setting `off`, or
  its task closed) and a link whose pull request ended
  without the hub's merge (a person merged or closed it) show state and reason null - only the hub's `merged` and the
  `merging` of a link whose outcome is pending stay shown; a pending outcome is also shown `merging` instead of the
  workgroup's `waiting`.
- **Audit and metric.** `workgroup.auto_merge` and `pr.auto_merge_setting` for the person's changes (the same values
  again change nothing and audit nothing); `pr.auto_merge` for every order, outcome and new waiting reason with the
  flags the hub decided on (never a key). The caller counts the events after the commit (`metrics.count`,
  `agent_auto_merge_total{result}`).
- **Locks.** `set_link` takes a key share of the link row, then the audit lock, then its rows - the order of the
  report (`agent_hub.contexts.watch._lock`), which takes the audit lock before any row of this module whenever an item
  carries `auto_merge`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import personwaits
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit, append_audits, held_within, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import admins, holds, hubfacts, mergerules, orders, owners, reads, review_columns, selfmerge
from agent_hub.automerge.conditions import (
    CONFLICT,
    DRAFT_NAMED,
    HAND_OVER,
    NO_READY_WRITER,
    NOT_ADMIN,
    READY_ENDED,
    READY_UNREAD,
    Conditions,
    Facts,
    author_alone,
    beside_author,
    class_reason,
    dispatch_wanted,
    draft_reason,
    first_missing,
    method_of,
    ready_wanted,
    review2_holds,
)
from agent_hub.automerge.reads import READ_REASONS
from agent_hub.automerge.rules import checks, draft_hold, policy
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.mergepolicy import constraints as wg_constraints
from agent_hub.mergepolicy import kept as wg_kept
from agent_hub.merging import freeze as merge_freeze
from agent_hub.merging import grants as merge_grants
from agent_hub.merging import policy as merging_policy
from agent_hub.merging import requests as merge_requests
from agent_hub.operations.releases import RELEASE_BASES  # the branches never an auto-merge base (ADR-695 section 2)
from agent_hub.orgs import rights
from agent_hub.pulls import held

if TYPE_CHECKING:
    from agent_hub.operations import readying
    from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
Key = tuple[str, int, str]
"""A link: `(wg_id, epoch, tag)`."""
MODE = "auto_merge"
ON, OFF, INHERIT = "on", "off", "inherit"
WAITING, MERGING, MERGED, STOPPED = "waiting", "merging", "merged", "stopped"
NOT_ELIGIBLE = "not_eligible"
"""The reason of a head in no class (`conditions.first_missing`, ADR-1276); `class_reason` says why."""
DRAFT = "draft"
"""The reason of a draft the hub marks ready itself (`conditions.draft_reason`), unless it cannot (`_not_marked`)."""
ENDED = (MERGED, STOPPED)
MAX_REFUSALS = 3
LACKING_FACTS = "workflows_permission_missing" + "_" * 14 + "A"
"""The facts key a waiting state keeps after a refusal for the missing permission `workflows` (`Outcome.lacking`,
`_against_head`) in place of the facts of the attempt: no facts are ever keyed so (the shape of a key,
`hub.auto_merge_state.facts_key`, but no hash), so `_facts` orders nothing on any facts of the same head - also when
develop moves and the facts key with it (Review 1 of #4187 at f012c1f7) -, only on a new head or once
`automerge.granted.decide_again` cleared it after a verification that shows the grant (ADR-1759 section 3). Kept only
where the hub watches that grant (`merging_policy.grant_watched`, Review 2 of #4187 at 515e2272)."""
PROTECTED_PATHS = (
    ".github/**",
    ".agent/ci.json",
    "src/agent_cli/a38_guard.py",
    "src/agent_cli/a38_review.py",
    "src/agent_cli/pr_guard_config.py",
    "src/agent_cli/pr_lifecycle.py",
    "src/agent_cli/readme_only.py",
    "src/agent_hub/automerge/**",
    "src/agent_hub/mergepolicy/**",
    "src/agent_hub/contexts/watch.py",
    "src/agent_hub/db/migrations/*_auto_merge*.sql",
    "src/agent_hub/operations/releases.py",
    "src/agent_hub/operations/register.py",
    "src/agent_runner/github/automerge*.py",
    "src/agent_runner/github/watch.py",
    "src/agent_runner/github/approval_policy.py",
    "src/agent_runner/github/approval-policy.json",
    "src/agent_runner/github/approval_gate.py",
    "src/agent_runner/github/merge.py",
    "src/agent_runner/github/merge_release.py",
    "src/agent_runner/github/review_rule.py",
    "src/agent_runner/crypto/prnotice.py",
    "src/agent_runner/reviews/criteria.py",
    "src/agent_runner/store/migrations/*_auto_merge*.sql",
    "src/agent_platform/automerge.py",
    "docs/platform/adr/695-auto-merge-per-task-and-pull-request.md",
    "docs/platform/adr/1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md",
    "docs/platform/adr/1658-one-merge-assessment-of-the-hub-compared-in-shadow.md",
    "docs/platform/adr/1688-the-merge-executor-decides-with-the-merge-assessment.md",
    "docs/pull-request-lifecycle.md",
    "contracts/changes/ADR-695.md",
    "contracts/changes/ADR-1276.md",
    "contracts/changes/ADR-1658.md",
    "contracts/changes/ADR-1688.md",
    "contracts/changes/MERGE-RELEASE-BASE.md",
    "contracts/modes/auto_merge.json",
    "contracts/api/workgroup-*auto-merge*.json",
    "contracts/audit/*auto_merge*.json",
    "contracts/enums/auto-merge-reasons.json",
)
"""The built-in protected paths of ADR-695 section 4: the gate itself always stays with a person - the guard and its
trusted configuration (with everything else below `.github/`), the hub's decision and the device's facts and merge with
what they read (the watch, the keys, the approval policy, the merge's checks, the merge criteria), the hub's merge
assessment of ADR-1658 (`agent_hub.mergepolicy`), their records, contracts, documents and the agent's command.
Globs as the hub matches them (`agent_hub.automerge.rules.paths.matches`; at most 64, the contract's
`protected_paths`)."""
DISPATCH_WORKFLOW = "ci-after-review-1.yml"
"""The CI gate of ADR-902 the device starts for a head without light checks (`dispatch`): it checks the Review 1
comment of the current head itself and dispatches the light workflows for exactly that head."""
TOLD = (
    "guard",
    "checks",
    "migrations",
    "not_mergeable",
    "changes_requested",
    "pr_text",
    "merge_criteria",
    "protected_path",
    "rules_mixed",
    "rules_release",
    "files_unread",
    "merge_method",
    NOT_ADMIN,
)
"""The waiting reasons of a head with clean reviews the task is told of (module docstring, "Told"): what holds a
finished pull request until a person or the session acts. `guard`, `checks` and `migrations` only for a state that
is `failure` (a missing, pending or running one is waited for, `_told`), `not_admin` only once nothing else holds the
head (`_to_tell`)."""
FILE_HOLDS = frozenset({"rules_mixed", "rules_release", "files_unread"})
"""The reasons of `TOLD` only a runner that announced `hold.files` has a text for (ADR-4767,
`agent_hub.device.features.HOLD_FILES`); an older one is told nothing of them (`_words`)."""
UNREAD = checks.UNREAD
"""The reason of the notice alone for `checks` or the gate's verdict while the fact of that name holds (`_blind`), and
for one of them or the migrations while it is withheld (`_withheld`; module docstring, "Told"): never stored, shown or
audited, and never a reason of `conditions.first_missing`. Only a runner that announced `notice.checks_unread` has a
text for it (`agent_hub.device.features.CHECKS_UNREAD`); an older one is told the reason it stands for
(`Decision.unread`)."""
WITHHELD_S = 600
"""How long a head holds a reason back that is withheld (`_withheld`, `State.withheld`): two ordinary rebuilds of the
facts, so one outage of GitHub of a few minutes tells nobody of a red check."""
UNREAD_MARK = f"_{UNREAD}"
"""The end of a `told_key` whose reason is none of `UNREAD_SPENT` while `UNREAD` may no longer be told for the head
(`told_key_of`): the key names the last reason alone, so another reason in between would forget it."""
UNREAD_SPENT = frozenset({UNREAD, "checks", "guard"})
"""The reasons after which `UNREAD` is not told for the same head any more."""
AUDIT_RELEASE, AUDIT_SETTING, AUDIT = "workgroup.auto_merge", "pr.auto_merge_setting", "pr.auto_merge"
FACT_FLAGS = (
    "open",
    "draft",
    "fork",
    "draft_hold",
    "base_listed",
    "base_release",
    "base_default",
    "base_excluded",
    "base_release_rule",
    "guard",
    "review2",
    "checks",
    "migrations",
    "mergeable",
    "changes_requested",
    "criteria",
    "protected",
    "approvals",
    "named_checks",
)
"""The facts an audit row of `pr.auto_merge` carries: flags, states and the count of approvals, never a key or time."""
FINISHED_FLAGS = (
    "head_release",
    "review1",
    "guard_source",
    "migration_files",
    "wording",
    "light_missing",
)
"""The facts of the owner's rule of 2026-12-14 an audit row carries when the facts hold them (flat values).
`red_checks` is not among them: a row holds at most 32 keys (`audit.chain.MAX_DETAIL_KEYS`), and the start it decides
is audited as the event `dispatched`."""
READ_AUDIT = ("source", "code", "status", "at", "remaining", "reset_at", "reconcile_seconds")
"""The values of a reason without facts an audit row carries, as `read_<name>` (module docstring, "Without facts"):
every value of `reads` but GitHub's message, which is text and stays with the state and the link's answer. A row of
such a reason carries no facts, so it stays far below `audit.chain.MAX_DETAIL_KEYS`."""


@dataclass(frozen=True)
class State:
    """A row of `hub.auto_merge_state`."""

    state: str
    reason: str | None = None
    head_key: str | None = None
    facts_key: str | None = None
    attempt: UUID | None = None
    refusals: int = 0
    updated_at: datetime | None = None
    restarted: bool = False
    """A person's setting restarted the link while its attempt's outcome was pending (only with `merging`): the
    attempt is kept for the report only (module docstring, "A person's setting")."""
    classed: bool = False
    """The hub decided the row for a link whose setting is `inherit` while its task's mode is off (module docstring,
    "Classes"); false for any other decision."""
    dispatched: str | None = None
    """The head key the hub ordered the start of the light checks for (module docstring, "Finished")."""
    method: str | None = None
    """The merge method of the open attempt (only with `merging`)."""
    readied: str | None = None
    """The head key the hub ordered the device to mark ready for review (module docstring, "Ready")."""
    told_key: str | None = None
    """The head key and waiting reason the task was last told of (`told_key_of`; module docstring, "Told"), with
    `UNREAD_MARK` where `UNREAD` is no longer told for the head: kept apart from `reason`, because whether a reason is
    told depends on facts that change while the reason stays."""
    ordered: UUID | None = None
    """The attempt the hub last ordered for the link (`_facts`): it stays when the state lets the attempt go, so a
    `merged` outcome of it that comes later is still taken and audited (`_merged`) without a read of the audit."""
    detail: dict[str, Any] | None = None
    """What the hub knows about a reason of `reads.READ_REASONS` (module docstring, "Without facts"); None with every
    other reason."""
    head_sha: str | None = None
    """The head of `head_key` in the clear (ADR-1316 P5: the hub's own facts of a core repository); the orders and the
    notices name it, so the device checks the head and writes it without a key of its own."""
    class_reason: str | None = None
    """Why the head is in no class (`conditions.CLASS_REASONS`), only while the row waits `not_eligible` (ADR-1276)."""
    handed: UUID | None = None
    """The attempt the hub handed to its merge executor (`_hand_over`, module docstring "Executed by the hub"): the
    link is handed while it equals the open `attempt` (`Link.handed`), read with the state and no statement of its
    own."""
    untold: dict[str, Any] | None = None
    """The notice of an outcome the hub took in its own pass (`hubdecide`, scope without a device), which nobody told
    the task yet: the next report of a device that opens the link (`Report.unopened`) hands it over as its `tell` and
    clears it (`_handed_tell`), so it reaches
    the session exactly once (amendment of 2026-12-28 to ADR-695 section 10 point 9)."""
    noted: list[str] | None = None
    """The waiting reasons of `head_key` audited already (`_wait_key`), so the hub's own pass writes no second
    audit row of a reason without a read of the audit (`name_wait`, ADR-1191 section 6). A reason of
    `reads.READ_REASONS` in it marks that the hub's pass named a hold in its place meanwhile: no report tells or audits
    it a second time.
    `OUTDATED` in it marks that the pass named a reason in place of an order taken back, or the other way round, so the
    next decision rests on what the last one left (`_taken_back`); its place says with which reason (`_marked`).
    `BASE_MARK` with the ID of an attempt marks that the hub's own merge of the base ended it (`_outcome`), so the link
    shows `outdated` and no refusal again after another reason in between (`_ended_as`)."""
    withheld: str | None = None
    """The head key, a space and the Unix time, with its fraction, of the first report that held a reason of that
    head back (`_held_back`, module docstring, "Told"). It says nothing of another head, and a hub before the column
    leaves it as it is."""

    def values(self) -> tuple[Any, ...]:
        return (
            self.state,
            self.reason,
            self.head_key,
            self.facts_key,
            self.attempt,
            self.refusals,
            self.restarted,
            self.classed,
            self.dispatched,
            self.method,
            self.readied,
            self.told_key,
            self.ordered,
            self.head_sha,
            self.detail,
            self.class_reason,
            self.handed,
            self.untold,
            self.noted,
            self.withheld,
        )


def told_key_of(head_key: str | None, reason: str, before: str | None = None) -> str:
    """The `told_key` of a waiting reason of a head: the head key, a space and the reason, with `UNREAD_MARK` behind one
    that is none of `UNREAD_SPENT` where the key `before` already holds `UNREAD` back for this head."""
    marked = reason not in UNREAD_SPENT and was_told(before, head_key, UNREAD)
    return f"{head_key} {reason}{UNREAD_MARK if marked else ''}"


def was_told(told_key: str | None, head_key: str | None, reason: str) -> bool:
    """Whether `reason` is not told for the head any more, by the key of the last notice: that one told it, or for
    `UNREAD` one of `UNREAD_SPENT` was told for the head before."""
    head, _space, last = (told_key or "").partition(" ")
    if not last or head != head_key:
        return False
    if reason == UNREAD:
        return last in UNREAD_SPENT or last.endswith(UNREAD_MARK)
    return last.removesuffix(UNREAD_MARK) == reason


@dataclass(frozen=True)
class Link:
    """What the hub decides auto-merge of one link on (module docstring, "Candidate")."""

    wg_id: UUID
    epoch: int
    tag: str
    task_id: UUID
    org_id: UUID
    task_open: bool
    ended: bool
    setting: str
    conditions: Conditions
    mode_on: bool
    enabled: bool
    identity_id: UUID | None
    account: bool
    state: State | None
    merge_order: UUID | None = None
    """The person's merge order that covers the link (`agent_hub.automerge.orders`, ADR-1433): its head needs no class
    (`Conditions.merge_order`, which `_link` sets from it)."""
    handed: bool = False
    """The open attempt went to the hub's merge executor (module docstring, "Executed by the hub"): the device never
    carries it out, and its outcome is the executor's (`_executed`)."""
    moved: bool = False
    """The hub stopped auto-merge of the link at an older head than the pull request has now
    (`merging.requests.HEAD_MOVED`; only with the state `stopped`): that end is the old head's (`lapsed`). Read with the
    stored state, so it says nothing about a state a decision set since (`decide`)."""

    @property
    def wanted(self) -> bool:
        """The setting (`on`), or the task's mode under `inherit`, wants auto-merge of the link; a link `inherit`
        without the mode is a candidate as well since the owner decision of 2026-12-14 (`by_class`, `candidate`), only
        `off` never."""
        return self.setting == ON or (self.setting == INHERIT and self.mode_on)

    @property
    def blocker(self) -> str | None:
        """What of the workgroup holds a wanted link: its switch, then its merge account."""
        if not self.enabled:
            return "workgroup_off"
        return None if self.account else "no_merge_account"

    @property
    def lapsed(self) -> bool:
        """The state still is the stop of an older head (`moved`): it says nothing about the present one. Not any more
        once a decision set another state for the present head."""
        return self.moved and self.state is not None and self.state.state == STOPPED

    @property
    def done(self) -> bool:
        """The hub ended auto-merge of the link: `merged`, or `stopped` at the head the pull request still has. The hub
        stops a link for the refusals of one head, so a new head is decided anew (`lapsed`); a person's `off` is a
        setting (`setting`), which no head changes."""
        if self.state is None or self.lapsed:
            return False
        return self.state.state in ENDED

    @property
    def by_class(self) -> bool:
        """Neither the setting nor the task's mode wants the link, and the setting does not refuse it (`inherit` with
        the mode off): the default, a candidate by the owner's decision of 2026-12-14 (module docstring, "Candidate");
        the assignment says so (`by_class`) and its rows record `classed` ("Classes")."""
        return self.setting == INHERIT and not self.mode_on

    @property
    def candidate(self) -> bool:
        wanted = self.wanted or self.by_class
        return wanted and self.blocker is None and self.task_open and not self.ended and not self.done

    @property
    def outcome_pending(self) -> bool:
        """The hub ordered an attempt whose outcome it has not taken (`merging`, which the schema keeps exactly with an
        attempt): the link stays assigned so the device can report it (module docstring, "Outcome pending";
        `OUTCOME_PENDING` in SQL)."""
        return self.state is not None and self.state.state == MERGING

    @property
    def untold_pending(self) -> bool:
        """The hub took an outcome in its own pass whose notice no report handed over yet (`State.untold`): the link
        stays assigned so the next report of the device tells the task (`_handed_tell`; `OUTCOME_PENDING` in SQL), only
        while the task is open: a closed task is told nothing."""
        return self.task_open and self.state is not None and self.state.untold is not None


PULL_OFF = (
    "EXISTS (SELECT 1 FROM (SELECT {link}.wg_id, {link}.epoch, {link}.tag, {link}.task_id) g LEFT JOIN LATERAL ("
    + merge_requests.TIE
    + ") mp(repo_id, number) ON true WHERE "
    + merge_requests.off_at("q", "mp.repo_id", "mp.number")
    # one question of every pull request the link may be: `OFFSET 0` keeps it from being planned for each of the three
    + " OR EXISTS (SELECT 1 FROM (SELECT u.org_id, u.full_name, mp.number FROM hub.core_repo u"
    " WHERE u.id = mp.repo_id AND u.unlisted_at IS NOT NULL UNION ALL SELECT gt.org_id, gt.repo, gt.number FROM "
    + merge_requests.GROUP_TIE
    + " gt WHERE mp.repo_id IS NULL UNION ALL SELECT np.org_id, np.repo, np.number FROM "
    + merge_requests.NAMED_PULL
    + " np OFFSET 0) p(org_id, repo, number) WHERE "
    + merge_requests.LINKS_OFF
    + "))"
)
"""Whether any link of the pull request the `hub.pr_link` row aliased `{link}` names is set `off` (`_link`):
the link's pull request (the one its setting row keeps, else that of its newest involvement row with a task link among
its `NEWEST_ROWS` newest, else the one its watch row names and its task worked on, `merging.requests.TIE`), probed for a
link not `merged` set `off` of any session, task and workgroup the hub keeps for the same core pull request, under every
key epoch (`merging.requests.off_at`, the pull request's side of `merging.requests.PULL_OFF`), or, for that pull
request once the organization took its repository off the list, for the one the links marked same with a link without a
tie are tied to then (`merging.requests.GROUP_TIE`), or for the one the
link or the links marked same with it name (`merging.requests.NAMED_PULL`), a link named as it or tied to it or an
unnamed one marked same with such a link (`merging.requests.LINKS_OFF`), which is how the links of a repository outside
the core list are found for the merge as well (`merging.requests.OUTSIDE_OFF`, which also holds for an unnamed link that
only shares a task: that one may be another pull request's, so no other link shows it); false for a link with neither a
core pull request nor a name. An opt-out holds for the pull request, the strictest setting wins (incident of
2026-12-22: DFXswiss/app#1981 was merged under a merge order through an older session's link left `inherit` while
the newest one was `off`)."""
_LINKS = (
    "SELECT l.wg_id, l.epoch, l.tag, l.task_id, t.org_id, t.state <> 'closed',"
    " l.outcome IS NOT NULL OR w.state IS NOT DISTINCT FROM 'merged', s.setting, s.conditions,"
    " EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = l.task_id AND m.mode = %(mode)s AND m.state = 'on'),"
    " COALESCE(r.enabled, true), r.identity_id,"
    " EXISTS (SELECT 1 FROM hub.credential c JOIN hub.github_enablement e ON e.identity_id = c.id AND e.wg_id = l.wg_id"
    " WHERE c.id = r.identity_id AND c.kind = 'github' AND c.owner_kind = 'org' AND c.owner_id = t.org_id),"
    " a.state, a.reason, a.head_key, a.facts_key, a.attempt, a.refusals, a.updated_at, a.restarted, a.classed,"
    " a.dispatched, a.method, a.readied, a.told_key, a.ordered, a.head_sha, a.reason_detail, a.class_reason, a.handed,"
    " a.untold, a.noted, a.withheld, "
    + orders.COVERING.format(link="l", task="t")
    + ", "
    + PULL_OFF.format(link="l")
    + ", CASE WHEN a.state = 'stopped' THEN EXISTS (SELECT 1 FROM ("
    + merge_requests.NEWEST_ROW.format(alias="h", wg="l.wg_id", epoch="l.epoch", tag="l.tag")
    + ") hn WHERE "
    + merge_requests.HEAD_MOVED.format(repo="hn.repo_id", number="hn.number", state="a")
    + ") ELSE false END FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    " LEFT JOIN hub.pr_link_auto_merge s ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag"
    " LEFT JOIN hub.auto_merge_release r ON r.wg_id = l.wg_id"
    " LEFT JOIN hub.auto_merge_state a ON a.wg_id = l.wg_id AND a.epoch = l.epoch AND a.tag = l.tag"
    " WHERE (l.wg_id, l.epoch, l.tag) IN (SELECT * FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]))"
)
NO_JIT = "SELECT pg_catalog.set_config('jit', 'off', %s)"
"""JIT off before `_LINKS` (`links`), for the rest of the transaction (true) or, where each statement runs on its own,
of the session, which the pool resets after its borrower (false). As `contexts.linkstates` has it for its pass: the
planner counts every branch of `PULL_OFF` for every link, most of which no link takes, so its estimate passes
`jit_above_cost` from a few links on. The compilation took about 160 ms in every call, the statement itself 2 ms for 50
links and 6 ms for 200 (#4999, `test_opt_out_timing.py`)."""
OUTCOME_PENDING = (
    "EXISTS (SELECT 1 FROM hub.auto_merge_state a"
    " WHERE a.wg_id = {link}.wg_id AND a.epoch = {link}.epoch AND a.tag = {link}.tag"
    " AND (a.state = 'merging' OR (a.untold IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.task ut WHERE ut.id = {link}.task_id AND ut.state <> 'closed'))))"
)
"""`Link.outcome_pending` or `Link.untold_pending` of the `hub.pr_link` row aliased `{link}`, for the watch's
assignment and report (`agent_hub.contexts.watch`): the link awaits a device's report for its auto-merge, the outcome of
its attempt or, while its task is open, the hand-over of the notice of an outcome the hub took itself (`State.untold`;
a closed task is told nothing, so its kept notice keeps no link assigned); a plain read without a lock."""


def conditions_of(stored: dict[str, Any] | None) -> Conditions:
    """The conditions of a stored (or requested) object; an absent field adds nothing."""
    found = stored or {}
    return Conditions(
        github_approvals=int(found.get("github_approvals", 0)),
        checks=tuple(str(name) for name in found.get("checks", ())),
        quiet_minutes=int(found.get("quiet_minutes", 0)),
    )


def conditions_json(conditions: Conditions) -> dict[str, Any]:
    return {
        "github_approvals": conditions.github_approvals,
        "checks": list(conditions.checks),
        "quiet_minutes": conditions.quiet_minutes,
    }


def _link(row: tuple[Any, ...]) -> Link:
    (wg_id, epoch, tag, task_id, org_id, task_open, ended, setting, stored, mode_on, enabled, identity_id, account,
     state, reason, head_key, facts_key, attempt, refusals, updated_at, restarted, classed, dispatched,
     method, readied, told_key, ordered, head_sha, detail, why, handed, untold, noted, withheld,
     merge_order, pull_off, moved) = row  # fmt: skip
    own = INHERIT if setting is None else cast(str, setting)
    return Link(
        moved=bool(moved),
        merge_order=cast(UUID | None, merge_order),
        wg_id=cast(UUID, wg_id),
        epoch=cast(int, epoch),
        tag=cast(str, tag),
        task_id=cast(UUID, task_id),
        org_id=cast(UUID, org_id),
        task_open=bool(task_open),
        ended=bool(ended),
        # an `off` of any link of the pull request holds for this one too (`PULL_OFF`): the strictest setting wins
        setting=OFF if pull_off else own,
        conditions=replace(conditions_of(stored), merge_order=merge_order is not None, self_merge=selfmerge.on()),
        mode_on=bool(mode_on),
        enabled=bool(enabled),
        identity_id=cast(UUID | None, identity_id),
        account=bool(account),
        state=None
        if state is None
        else State(
            state,
            reason,
            head_key,
            facts_key,
            attempt,
            refusals,
            updated_at,
            bool(restarted),
            bool(classed),
            dispatched,
            method,
            readied,
            told_key,
            ordered,
            detail,
            head_sha,
            why,
            handed,
            untold,
            noted,
            withheld,
        ),
        handed=attempt is not None and handed == attempt,
    )


def links(connection: Connection, keys: Iterable[Key], *, alone: bool = False) -> dict[Key, Link]:
    """The links of `keys` that exist, by `(wg_id as text, epoch, tag)`. `alone`: the connection is in autocommit, where
    a setting of the transaction would end with the statement that makes it (`NO_JIT`); the pool must reset it."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        return {}
    connection.execute(NO_JIT, (not alone,))
    rows = connection.execute(
        _LINKS,
        {
            "mode": MODE,
            "wgs": [wg for wg, _epoch, _tag in wanted],
            "epochs": [epoch for _wg, epoch, _tag in wanted],
            "tags": [tag for _wg, _epoch, tag in wanted],
        },
    ).fetchall()
    found = {(str(row[0]), int(row[1]), str(row[2])): _link(row) for row in rows}
    return found


def view(link: Link) -> dict[str, Any]:
    """The `auto_merge` of a link answer (`api/objects.json#/$defs/pr_link_auto_merge`, module docstring)."""
    # the hub stopped an older head: nothing of that state says anything about the present one (`Link.lapsed`), which
    # waits for its first decision; the state that decision sets is shown, since the hub's pass keeps its order only
    # when the answer says `merging` (`hubdecide._ordered_only`)
    state = None if link.lapsed else link.state
    shown: dict[str, Any] = {
        "state": None if state is None else state.state,
        "reason": None if state is None else state.reason,
        "detail": None if state is None else state.detail,
    }
    # nothing wants it any more, or its pull request ended without the hub's merge (a person merged or closed it,
    # `ended`): no old state, only the hub's merge stays shown - and a pending outcome (`merging`) until it is taken
    # (the link stays assigned for it, whatever changed since the order)
    gone = not ((link.wanted or link.by_class) and link.task_open) or link.ended
    if link.outcome_pending:
        pass  # the stored `merging`
    elif gone and (state is None or state.state != MERGED):
        shown = {"state": None, "reason": None, "detail": None}
    elif link.candidate:
        # before the hub's first decision of the link or of its new head: no report has reached it yet
        shown = {"state": WAITING, "reason": "not_read_yet", "detail": None} if state is None else shown
    elif not link.done:  # wanted, task open, not ended (above) and no candidate: the workgroup holds it (`blocker`)
        shown = {"state": WAITING, "reason": link.blocker, "detail": None}
    detail = shown.pop("detail")
    why = None if state is None else state.class_reason
    return {
        "setting": link.setting,
        "conditions": conditions_json(link.conditions),
        "effective": link.candidate,
        **shown,
        # only where there is one, so a client before ADR-1316 P5 still reads every other link (contracts/changes/
        # ADR-695.md, rollout)
        **({} if detail is None else {"detail": detail}),
        "refusals": 0 if state is None else state.refusals,
        "updated_at": None if state is None or state.updated_at is None else format_time(state.updated_at),
        # only while the head waits `not_eligible` (ADR-1276): a client before it reads every other row as before
        **({"class_reason": why or "unread"} if shown["reason"] == NOT_ELIGIBLE else {}),
        # only where a person's merge order covers the link (ADR-1433), as `class_reason`
        **({} if link.merge_order is None else {"merge_order": str(link.merge_order)}),
    }


def views(connection: Connection, wg_id: UUID | str, keys: Iterable[tuple[int, str]]) -> dict[tuple[int, str], Any]:
    """The `auto_merge` of each link `(epoch, tag)` of the workgroup that exists. The job `contexts.link_states`
    (`agent_hub.contexts.linkstates`) stores it for the lists and counts by it which open links wait."""
    found = links(connection, ((str(wg_id), epoch, tag) for epoch, tag in keys))
    return {(epoch, tag): view(link) for (_wg, epoch, tag), link in found.items()}


def assignment(link: Link) -> dict[str, Any] | None:
    """The `auto_merge` of an assignment item, None for a link that is no candidate and whose outcome is not pending;
    never an attempt (WP-29a, RG-04: the hub orders no device to merge), only the ID of a pending attempt a device was
    ordered before (`pending_attempt`), the merge account only while the workgroup holds nothing (module docstring,
    "Carried out")."""
    if not (link.candidate or link.outcome_pending or link.untold_pending):
        return None
    found: dict[str, Any] = {
        "identity_id": str(link.identity_id) if link.blocker is None else None,
        "protected_paths": list(PROTECTED_PATHS),
        "release_bases": list(RELEASE_BASES),
        "checks": list(link.conditions.checks),
        "attempt": None,  # kept for runners before WP-29a, which read the field; a device merges nothing
        "finished": True,  # the hub merges by the owner's rule of 2026-12-14 (module docstring, "Finished")
    }
    if link.outcome_pending and not link.handed:
        found["pending_attempt"] = {"id": str(cast(State, link.state).attempt)}
    if link.by_class:
        # the link is decided by its class alone (module docstring, "Classes"); no order to a device names it any more
        found["by_class"] = True
    return found


def assignments(connection: Connection, keys: Iterable[Key]) -> dict[Key, dict[str, Any]]:
    """The `auto_merge` of the candidates among `keys` and of the links whose outcome is pending
    (`GET /v1/device/pr-watch`, which runs each statement on its own: `links`, `alone`)."""
    found = {key: assignment(link) for key, link in links(connection, keys, alone=True).items()}
    return {key: value for key, value in found.items() if value is not None}


_AWAITED = "SELECT attempt FROM hub.auto_merge_state WHERE attempt = ANY(%s::uuid[])"
"""The attempts among the IDs some link still awaits the outcome of: the schema keeps `attempt` exactly with
`merging` (`auto_merge_state_attempt`)."""


def settled(connection: Connection, ids: Iterable[UUID]) -> list[str]:
    """`POST /v1/device/auto-merge-attempts`: of the attempt IDs a device holds unreported rows of, in the order asked,
    those the hub no longer awaits (module docstring, "Settled") - no link is `merging` with the attempt: the hub took
    its outcome, or the link waits for it no more (its rows went with the link). An attempt ID is never ordered again
    once its link left `merging` with it, so the answer is final. A plain read without a lock; the device learns only
    whether an ID it names is still awaited."""
    asked = list(dict.fromkeys(ids))
    awaited = {row[0] for row in connection.execute(_AWAITED, (asked,)).fetchall()}
    return [str(ident) for ident in asked if ident not in awaited]


# ---------------------------------------------------------------------------------------------- the decision


Event = tuple[str, UUID | None, str | None, str | None]
"""An event of a decision: its name, the attempt (None for `waiting`), the reason and the refusal code."""
WAITING_EVENT = "waiting"
"""The event of a candidate whose first missing condition is new (`_facts`): the task learns why the merge waits."""
DISPATCHED = "dispatched"
"""The event of an order to start the light checks of a head that has none (module docstring, "Finished")."""
READIED = "readied"
"""The event of an order to mark a finished draft ready for review (module docstring, "Ready")."""
UNCLEAR = "upstream_error"
"""The code of an `outdated` outcome after a merge call without a clear answer (`_outcome`): counted like a refusal."""
NOT_READY = "not_ready"
"""The event of a hub Ready of the head that ended without the write (WP-29b, Review 2 of #1939,
`readying.failed`): the task is told (the device's text `automerge.TELL_TEXTS["not_ready"]`, which runners before
WP-29b know as their own notice) and the Ready is wanted again (`_ready_failed`)."""
TELL_ORDER = (MERGED, STOPPED, "refused", READIED, NOT_READY, WAITING_EVENT)
"""The events the task is told of, the first of a decision in this order (`_tell`)."""


@dataclass(frozen=True)
class Outcome:
    """The outcome of an attempt the device reports. `workflows`: the hub's executor refused it for the missing
    permission `workflows` (`merging_policy.WORKFLOWS_REFUSED`), which says something about the installation, not the
    head, so it counts nothing against the head (`_against_head`). `lacking`: such a refusal where the hub watches that
    grant (`merging_policy.grant_watched`), so it waits for a new head or the grant instead of new facts.
    `base_taken`: an `outdated` attempt whose head the hub itself moved with its merge of the base (`_BASE_TAKEN`), so
    the facts it was ordered on are not ordered again (`_outcome`)."""

    id: UUID
    outcome: str
    code: str | None
    lacking: bool = False
    workflows: bool = False
    base_taken: bool = False


@dataclass(frozen=True)
class Report:
    """The `auto_merge` of a report item: the outcome of an attempt (the facts are the hub's own, `hubfacts`)."""

    attempt: Outcome | None
    unopened: bool = False
    """The device could not open the link (the item's reason `unopened`): it hands no `tell` of the answer to the
    session (`agent_runner.github.watch.answered` takes tells only of the links it opened), so the report hands no kept
    notice over and consumes none (`_handed_tell`, Review 2 of #3843)."""


@dataclass(frozen=True)
class Scope:
    """Who reports, for the audit: the device and the task's newest main session; both None when the hub decides a
    finished link itself (`agent_hub.automerge.hubdecide`), audited with the actor `hub`."""

    device: UUID | None
    session_id: UUID | None


@dataclass
class Decision:
    """The state as the decision goes on, the events to audit and count, and the attempt ordered now."""

    state: State | None
    events: list[Event]
    ordered: State | None = None
    dispatch: str | None = None
    """The head key the light checks are to be started for now (module docstring, "Finished")."""
    ready: str | None = None
    """The head key whose draft is to be marked ready for review now (module docstring, "Ready")."""
    ready_by_device: bool = False
    """The Ready of `ready` goes to the device as an order, as before WP-29b: the hub cannot write for the organization
    and the device did not announce `ready.hub` (`_readied`)."""
    waiting: str | None = None
    """The waiting reason of the report's head the task is to be told of now (`_told`, and not told for this head
    yet: `State.told_key`), or a reason without facts that is new for the link (`_facts`, module docstring "Without
    facts")."""
    unread: str | None = None
    """The reason `waiting` stands for while it is `UNREAD` (`checks`, `guard` or `migrations`), which an older runner
    is told."""
    withheld: bool = False
    """`waiting` is `UNREAD` for a reason that is withheld (`_withheld`), not for checks that did not read."""
    missing: str | None = None
    """The first missing condition of the decision, on which everything after it is decided (`_ready_failed`): the shown
    reason of a held draft (`State.reason`) names its hold instead of `draft`. None where the two are the same."""


Drafted = Callable[[Facts, State | None], str]
"""The reason a draft shows, by its facts and the state before the decision (`_draft_shown`)."""


def _locked(connection: Connection, key: Key) -> State | None:
    row = connection.execute(
        "SELECT state, reason, head_key, facts_key, attempt, refusals, updated_at, restarted, classed, dispatched,"
        " method, readied, told_key, ordered, reason_detail, head_sha, class_reason, handed, untold, noted, withheld"
        " FROM hub.auto_merge_state WHERE wg_id = %s AND epoch = %s AND tag = %s FOR UPDATE",
        key,
    ).fetchone()
    return None if row is None else State(*row)


def ordered_here(state: State | None, attempt: UUID) -> bool:
    """Whether the hub ordered `attempt` for the link: the state holds it as its open attempt or as the attempt it last
    ordered (`State.ordered`, kept when the state let the attempt go) - a read of the locked row, never of the audit
    (ADR-1191 section 6)."""
    return state is not None and attempt in (state.attempt, state.ordered)


def _merged(decision: Decision, outcome: Outcome, *, ordered: bool) -> bool:
    """A `merged` outcome (`_outcome`): the link is merged and the merge audited with its attempt - the open attempt, or
    one the hub ordered for this link (`ordered`, `ordered_here`) but no longer holds; an attempt the hub never ordered
    for it changes nothing - also on a link without a state row, which the hub never ordered an attempt for -, and a
    link merged already (a repeated report of its merge) writes no second row."""
    state = decision.state
    if state is None:
        return False
    if state.state == MERGED:
        return True
    if state.attempt != outcome.id and not ordered:
        return False
    decision.state = replace(state, state=MERGED, reason=None, attempt=None, restarted=False, method=None)
    decision.events.append((MERGED, outcome.id, None, None))
    return True


def _against_head(decision: Decision, state: State, outcome: Outcome) -> bool:
    """A refusal, or an `outdated` with the code `UNCLEAR` (a device's merge call without a clear answer, or an end of
    the hub's executor that is neither a refusal of the head nor GitHub's missing answer, `_executed`), counted against
    the head (`_outcome`): after `MAX_REFUSALS` of one head the link is `stopped` for that head and the task told, so
    a head that keeps failing gets no order every round; True when it stops.
    The facts of a refused attempt stay - the hub orders again only on new facts (ADR-695 section 7) -, while the same
    facts may be ordered again after an unclear answer: GitHub refused nothing about the head. A refusal for the missing
    permission `workflows` (`Outcome.workflows`) is not counted: it says something about the installation, not the head,
    so it never stops a head for good, and a grant given later merges it at once (Review 1 of #4332 at 36cf67d7). Where
    the hub watches that grant (`Outcome.lacking`) the state keeps `LACKING_FACTS` in place of its facts, so no new
    facts of the same head order it again - develop moving changes the facts key -, only a new head or a verification
    newer than the refusal that shows the grant (`automerge.granted`), at most once per verification (ADR-1759 section
    3); elsewhere it keeps its facts, and new facts of the head order it again."""
    refused = outcome.outcome == "refused"
    name = "refused" if refused else "outdated"
    lacking = refused and outcome.lacking
    refusals = state.refusals + (0 if refused and outcome.workflows else 1)
    decision.events.append((name, outcome.id, name, outcome.code))
    if refusals >= MAX_REFUSALS:
        decision.state = replace(state, state=STOPPED, reason=STOPPED, attempt=None, refusals=MAX_REFUSALS, method=None)
        decision.events.append((STOPPED, outcome.id, STOPPED, outcome.code))
        return True
    after = replace(state, state=WAITING, reason=name, attempt=None, refusals=refusals, method=None)
    kept = LACKING_FACTS if lacking else after.facts_key if refused else None
    decision.state = replace(after, facts_key=kept)
    return False


def _outcome(decision: Decision, outcome: Outcome, *, ordered: bool = False) -> bool:
    """Take the outcome of the open attempt; True when the decision ends here (`merged`, `stopped`). A refusal or an
    outdated attempt of another attempt changes nothing, but the merge of an attempt the hub ordered for the link
    (`ordered`) always ends the link and is audited, also when the hub no longer awaits it - a state that holds another
    attempt or none: it is still the merge of the pull request by the merge account, and every merge
    writes its `pr.auto_merge` row `merged` (owner decision of 2026-12-15; a link merged already writes none twice,
    `_merged`). After a person's setting restarted the link (`restarted`), a refusal or an outdated attempt is audited
    and then the link starts afresh as `set_link` starts it (`waiting`, no refusals, no facts of an attempt): the
    person's setting applies to the same report's facts. After the hub's own merge of the base (`Outcome.base_taken`)
    the facts of the attempt stay in both cases: a report may still hold the facts of the old head it read before the
    new one came, and another order of them would end as a refusal of a head nobody refused (`_refused_on`). The mark of
    the attempt (`_base_mark`) stays with them: a report without fresh facts, or another wait, replaces the reason."""
    state = decision.state
    if outcome.outcome == MERGED:
        return _merged(decision, outcome, ordered=ordered)
    if state is None or state.attempt != outcome.id:
        return False
    facts_key = state.facts_key if outcome.base_taken else None
    if state.restarted:
        refused = outcome.outcome == "refused"
        name, code = ("refused", outcome.code) if refused else ("outdated", None)
        decision.events.append((name, outcome.id, name, code))
        decision.state = State(
            WAITING,
            OUTDATED if outcome.base_taken else None,
            facts_key=facts_key,
            head_key=state.head_key,
            dispatched=state.dispatched,
            readied=state.readied,
            told_key=state.told_key,
            ordered=state.ordered,
            untold=state.untold,
            noted=[_base_mark(outcome.id)] if outcome.base_taken else None,
            withheld=state.withheld,
        )
        return False
    if outcome.outcome == "refused" or outcome.code == UNCLEAR:
        return _against_head(decision, state, outcome)
    if outcome.base_taken:
        state = replace(state, noted=_with(_audited(state.noted) or [], _base_mark(outcome.id)))
    # outdated: the same facts may be ordered again, unless the hub itself moved the head
    decision.state = replace(state, state=WAITING, reason="outdated", attempt=None, facts_key=facts_key, method=None)
    decision.events.append(("outdated", outcome.id, "outdated", None))
    return False


REFUSED = "refused"
OUTDATED = "outdated"
"""The reason of an attempt the hub took back or that ended without a word on the head. In `State.noted` it is the mark
of `name_wait` that the shown reason says something else about an order taken back than the last decision did
(`_taken_back`); every decision drops it."""
BASE_MARK = "base_taken"
"""The mark in `State.noted` of an attempt the hub's own merge of the base ended (`_base_mark`)."""
RESUMED = frozenset({*READ_REASONS, REFUSED, OUTDATED})
"""The reasons after which a report names a wait once more, although the head named it before (`_repeats`): the hub
could not read the head, or an attempt ended, in between."""


def _wait_key(reason: str, why: str | None) -> str:
    """A waiting reason in `State.noted`: the reason, for a head in no class with why (`State.class_reason`) and for a
    wait for the workgroup's constraints with its cause (`_cause`), since another cause names another repair."""
    return reason if why is None else f"{reason}:{why}"


def _base_mark(attempt: UUID) -> str:
    """The mark `BASE_MARK` of `attempt`. It names the attempt, so one left from an earlier order says nothing of the
    last one (`_ended_as`); a new head drops it (`_noted`)."""
    return f"{BASE_MARK}:{attempt}"


def _cause_shown(state: State) -> str | None:
    """The cause the row shows with a wait for the workgroup's constraints (`mergepolicy.kept.told`), else None."""
    return state.detail["code"] if state.reason == CONSTRAINTS_UNJUDGED and state.detail else None


def _noted(state: State | None, head_key: str | None) -> list[str]:
    """The waits of the head audited so far, the shown one among them (`State.noted`; a row of a hub before the column
    names only that one). A refused and an outdated attempt are audited as such and are no wait, nor is the mark
    `OUTDATED`. Of another head only the marks of `reads.READ_REASONS` stay, which speak of no head."""
    if state is None:
        return []
    kept = _audited(state.noted) or []
    if state.state == WAITING and state.reason not in (None, REFUSED, OUTDATED):
        kept = _with(kept, _wait_key(state.reason, state.class_reason or _cause_shown(state)))
    return kept if state.head_key == head_key else [key for key in kept if key in READ_REASONS]


def _with(noted: list[str], key: str) -> list[str]:
    """`noted` with `key` among them."""
    return noted if key in noted else [*noted, key]


def _audited(noted: list[str] | None) -> list[str] | None:
    """`noted` without the mark `OUTDATED`: what a decision leaves."""
    return [key for key in noted or () if key != OUTDATED] or None


def _unmarked(noted: list[str]) -> list[str]:
    """`noted` without the marks of the hub's own pass (`State.noted`)."""
    return [key for key in noted if key not in READ_REASONS and key != OUTDATED]


def _with_mark(noted: list[str], key: str) -> list[str]:
    """`noted` with the mark `OUTDATED` where `_marked` finds it again: first beside a shown `outdated`, else last,
    right behind the shown wait `key`."""
    if key == OUTDATED:
        return [OUTDATED, *noted]
    return [*(name for name in noted if name != key), key, OUTDATED]


def _marked(state: State) -> bool:
    """Whether the mark `OUTDATED` in `State.noted` was written with the reason the row shows (`_with_mark`). A hub
    before the column, back after a rollback, writes a reason and leaves `noted`: a mark beside another reason than its
    own says nothing."""
    noted = state.noted or []
    if state.reason == OUTDATED:
        return noted[:1] == [OUTDATED]
    if state.reason is None:
        return False
    return noted[-2:] == [_wait_key(state.reason, state.class_reason or _cause_shown(state)), OUTDATED]


def _repeats(before: State | None, head_key: str | None, key: str) -> bool:
    """Whether a report that moves the link to the wait `key` audits nothing: the head named it before, and the link
    does not come from a reason of `RESUMED`. After one, a refused or outdated attempt or a failed read, the wait gets
    another row although the head has one. An `outdated` the hub's own pass named ended no attempt."""
    if before is None or key not in _noted(before, head_key):
        return False
    return before.reason not in RESUMED or (before.reason == OUTDATED and _marked(before))


def _at_head(state: State, facts: Facts) -> State:
    """The state moved to the head of the facts. For a new head no refusal of the old one counts, its waits are named
    anew, and the placeholder of a refusal for the missing permission `workflows` (the same for every head) goes with
    it, so the new head is never kept waiting by it."""
    if facts.head_key != state.head_key:
        kept = None if state.facts_key == LACKING_FACTS else state.facts_key
        noted = _noted(state, facts.head_key) or None
        state = replace(state, head_key=facts.head_key, refusals=0, facts_key=kept, noted=noted)
    return replace(state, head_sha=facts.head_sha, class_reason=None)  # the head in the clear for orders and notices


def _refused_on(state: State, facts: Facts) -> bool:
    """Whether the head's last attempt was refused on these facts, or ended because the hub itself merged the base into
    the head (`_outcome`), so the hub orders nothing before new ones; `state` as `_at_head` leaves it. Refused for the
    missing permission `workflows` it waits for a new head or the grant (`LACKING_FACTS`), whatever facts of the head
    follow, but only while the hub watches the grant - a placeholder kept before an upgrade or before the move to the
    organization's own installation waits for no watcher, so the facts of the head order it again (Review 2 of
    #4332 at ac68ad7f, finding 4)."""
    if state.facts_key == LACKING_FACTS:
        return merging_policy.grant_watched()
    return state.facts_key == facts.facts_key


def _ended_as(before: State) -> str:
    """The reason a link shows that orders nothing on the facts of its last attempt (`_refused_on`): `refused`, and
    `outdated` while it waits for the head the hub's own merge of the base made (`_outcome`), which nobody refused. The
    mark of the last order says so whatever the link showed since (`_base_mark`), and the shown `outdated` for a row
    without that mark, which an earlier hub wrote; an `outdated` the hub's own pass named says nothing of the attempt
    (`_marked`)."""
    if before.ordered is not None and _base_mark(before.ordered) in (before.noted or ()):
        return OUTDATED
    return OUTDATED if before.reason == OUTDATED and not _marked(before) else REFUSED


def _without_facts(decision: Decision, state: State, reason: str, detail: dict[str, Any]) -> None:
    """The decision of a report without facts (`_facts`): `reason` and `detail` of `reads.reason_of`."""
    same = state.state == WAITING and state.reason == reason
    if reason not in READ_REASONS:
        # a condition the reader's own row names (`reads.missing`): shown until the facts are fresh, which decide and
        # tell it; audited here once it changed, since the facts audit only what differs from the shown reason
        noted = _unmarked(state.noted or []) or None
        if not same:
            noted = _with(_unmarked(_noted(state, state.head_key)), reason)
            if not _repeats(state, state.head_key, reason):
                decision.events.append((WAITING_EVENT, None, reason, None))
        decision.state = replace(state, state=WAITING, reason=reason, detail=None, class_reason=None, noted=noted)
        return
    noted = _audited(state.noted)
    if same or reason not in (noted or ()):  # else the hub's pass named a hold in its place meanwhile
        if not (same and state.detail == detail):
            # why the hub has no facts: audited with its detail whenever it changed, not on every report alike
            decision.events.append((WAITING_EVENT, None, reason, None))
        if not same:
            decision.waiting = reason  # the task is told once per new reason (module docstring, "Without facts")
            noted = _unmarked(noted or []) or None  # another reason was told: an earlier one is news again
    decision.state = replace(state, state=WAITING, reason=reason, detail=detail, class_reason=None, noted=noted)


def _facts(
    decision: Decision,
    link: Link,
    facts: Facts | None,
    now: datetime,
    unread: tuple[str, dict[str, Any]] | None = None,
    *,
    records: bool = False,
    drafted: Drafted | None = None,
) -> None:
    """The decision of a candidate without an open attempt on the facts of the report (module docstring); `drafted`
    says what a draft shows (`_draft_shown`; every report with facts names it), for the shown reason alone; `unread` is
    the reason and detail of a report without facts (`reads.reason_of` of the report's prefetch). With `records` (the
    switch `records_decide`, a pull request in its scope) no start of the CI gate is ordered: the gate reads the
    Review 1 comment and starts nothing then; the hub's flow starts the light checks on the Review 1 record
    (`agent_hub.prflow.plan.record_dispatch`)."""
    before = replace(decision.state or State(WAITING), classed=link.by_class)
    if facts is None:
        # `decide` reads the reason of every report without facts
        _without_facts(decision, before, *cast(tuple[str, dict[str, Any]], unread))
        return
    waited = (before.head_key, before.reason, before.class_reason)
    state = _at_head(before, facts)
    if state.noted is not None:  # a report with facts moved the link on: the marks of the hub's pass are used up
        state = replace(state, noted=_unmarked(state.noted) or None)
    missing = first_missing(facts, link.conditions, now, enabled=link.enabled, account=link.account)
    if missing is not None:
        why = class_reason(facts, asked=link.by_class) if missing == NOT_ELIGIBLE else None  # ADR-1276
        beside = beside_author(facts, link.conditions, now, missing)
        if not records and dispatch_wanted(facts, beside) and state.dispatched != facts.head_key:
            # a head with a clean Review 1 and no run of a required light workflow: its CI gate is started once per
            # head (module docstring, "Finished"); a red check never starts it
            state = replace(state, dispatched=facts.head_key)
            decision.dispatch = facts.head_key
            decision.events.append((DISPATCHED, None, missing, None))
        if ready_wanted(facts, link.conditions, now, missing) and state.readied != facts.head_key:
            # a finished draft - both reviews clean, no person's hold, nothing else but its draft and what only its
            # checks can bring - is marked ready once per head (module docstring, "Ready"); its light checks follow
            state = replace(state, readied=facts.head_key)
            decision.ready = facts.head_key
            decision.events.append((READIED, None, missing, None))
        # what holds a draft is stored and shown in place of `draft`; everything above and below is decided on `missing`
        decision.missing = missing
        shown = missing
        if drafted is not None and missing == DRAFT:
            shown = drafted(facts, before)
        if (facts.head_key, shown, why) != waited:
            # a condition the head misses that was not audited yet (a new head, another first condition, or another
            # reason it is in no class): audited on the task with the facts, so nobody waits without knowing why (#1028)
            named_wait = _wait_key(shown, why)
            state = replace(state, noted=_with(_unmarked(_noted(before, facts.head_key)), named_wait))
            if not _repeats(before, facts.head_key, named_wait):
                decision.events.append((WAITING_EVENT, None, shown, None))
        decision.state = replace(state, state=WAITING, reason=shown, class_reason=why)
        named = _to_tell(missing, beside, facts, link.conditions, now)
        told = UNREAD if _blind(named, facts) else named
        if told is not None and _withheld(told, facts) and not was_told(state.told_key, facts.head_key, told):
            told = _held_back(decision, told, facts, now)
        if told is not None and not was_told(state.told_key, facts.head_key, told):
            # told once per head and reason, whenever the facts make the reason one to tell - also when the reason
            # itself stayed (a pending check that fails, a gate red for a check that fails, reviews that became clean)
            decision.waiting = told
            decision.unread = named if told == UNREAD else None
        return
    if _refused_on(state, facts):
        # wait for new facts, and say so - also after a report in between that was unread or missed a condition (its
        # reason would stay shown although every condition holds now)
        decision.state = replace(state, state=WAITING, reason=_ended_as(before))
        return
    attempt = UUID(uuid7(int(now.timestamp() * 1000)))
    # every condition holds, `merge_method` among them: GitHub allows the method on the base
    method = method_of(facts)
    decision.state = replace(
        state, state=MERGING, reason=None, facts_key=facts.facts_key, attempt=attempt, method=method, ordered=attempt
    )
    decision.ordered = decision.state
    decision.events.append(("ordered", attempt, None, None))


def finished_reviews(facts: Facts | None, given: Conditions | None = None) -> bool:
    """Both reviews of the head are clean (`review1` and `review2` clean; `waived`, the word of an older runner, is no
    clean Review 2, ADR-1153): the pull request is finished as far as the reviews go, so a reason that holds it is told
    (module docstring, "Told") in words that say both reviews were clean. Where Review 2 follows the merge
    (`Conditions.review2_after` of the link's conditions `given`), a clean Review 1 finishes them while no Review 2 of
    the head is there yet; one with a merge blocker never does (`review2_holds`)."""
    if facts is None or facts.review1 != "clean":
        return False
    follows = given is not None and given.review2_after is True
    return facts.review2 == "clean" or (follows and not review2_holds(facts.review2, after=True))


def _gated(reason: str | None, facts: Facts) -> bool:
    """`reason` is `checks` or the gate's own verdict, which are `failure` while the gate holds the head."""
    return reason == "checks" or (reason == "guard" and facts.guard_source == "approval")


def _blind(reason: str | None, facts: Facts) -> bool:
    """Whether the task is told `UNREAD` in place of `reason`: checks or workflow runs did not read and nothing that did
    is a failure, so nobody knows whether a check is red. A verdict of the gate that is red for a reason of its own (a
    head several pull requests share) stays `guard` (`guard_refused`); where nobody knows why it is red, it is told as
    `guard` once everything reads."""
    if reason == "guard" and facts.guard_refused is True:
        return False
    return _gated(reason, facts) and facts.checks_unread is True


def _withheld(reason: str, facts: Facts) -> bool:
    """Whether `reason` may prove harmless, so the task hears of it in its own name only once the time of the head has
    passed (`_held_back`): it is `checks`, or the verdict of the gate that follows the checks, and what makes them red
    may be none of the head (`checks_withheld`), or it is the verdict or the migrations, and that did not read itself.
    Of facts whose build says nothing of this (`tell_judged`) all three may. Asked after `_blind`: where the checks did
    not read, the task is told that alone and no time runs."""
    if reason not in ("checks", "guard", "migrations"):
        return False
    if facts.tell_judged is not True:
        return True
    if reason == "migrations":
        return facts.migrations_unread is True
    if reason == "guard" and (facts.guard_unread is True or facts.guard_refused is True):
        return facts.guard_unread is True
    return _gated(reason, facts) and facts.checks_withheld is True


def _held_back(decision: Decision, reason: str, facts: Facts, now: datetime) -> str | None:
    """What the task is to be told of a `reason` that is withheld (`_withheld`): `UNREAD`, nothing where no build judged
    it, and the reason itself once the time of the head is over. That time begins with the first report of the head that
    comes here, delivered or not, and only another head begins one anew (`State.withheld`)."""
    state = cast(State, decision.state)
    head, _space, since = (state.withheld or "").partition(" ")
    if head != facts.head_key:
        since = str(now.timestamp())
        decision.state = replace(state, withheld=f"{facts.head_key} {since}")
    if (now - datetime.fromtimestamp(float(since), UTC)).total_seconds() >= WITHHELD_S:
        return reason
    decision.withheld = True
    return UNREAD if facts.tell_judged is True else None


def _only_running(reason: str | None, facts: Facts) -> bool:
    """`reason` holds the head only until its running checks end: everything read and nothing ended red."""
    running = _gated(reason, facts) and facts.checks_running is True
    return running and facts.workflow_red is False and facts.checks_unread is not True


def _told(reason: str | None, facts: Facts | None, given: Conditions | None = None) -> bool:
    """A waiting reason of a finished head the task is told of (`TOLD`); none while a required light workflow has no
    run on the head and no check failed but the verdicts on A38 (`red_checks` false): the hub has the light checks
    started (`dispatch_wanted`) or waits for them, and the gate's verdict or the checks are red only for the missing
    runs, which nobody has to act on. The same while a check still runs (`checks_running`) and nothing else keeps
    `checks` red (`workflow_red` exactly `False`: a required workflow or a skipped check may hold it without a red
    check): until the check ends, the gate holds the head, which makes `checks` and its own verdict (`guard` of the
    source `approval`) `failure`. Nothing here bounds that wait: a check that never ends keeps the task untold, and the
    link shows the reason. A head whose checks or workflow runs did not read (`checks_unread`) is no such wait: nobody
    knows what ended there, so it is told (as `UNREAD`, `_blind`). That fact covers no other read: a gate, its verdict,
    migrations or an ignored row that did not read is told like a failure, held back first (`_withheld`), and facts of
    a build before the fact are judged without it. A state that is only waited for is never told: `checks`, `guard` and
    `migrations` only when they are `failure`."""
    if reason not in TOLD or not finished_reviews(facts, given):
        return False
    found = cast(Facts, facts)
    if found.red_checks is False and (found.light_missing is True or _only_running(reason, found)):
        return False
    states = {"checks": found.checks, "guard": found.guard, "migrations": found.migrations}
    return reason not in states or states[reason] == "failure"


def _to_tell(missing: str, beside: str | None, facts: Facts, given: Conditions, now: datetime) -> str | None:
    """The reason the task is told of (`_told`), None for none: what the head misses besides `not_admin` (`beside`)
    first, since its task can act on it; `not_admin` itself once nothing else holds the head (`author_alone`)."""
    if _told(beside, facts, given):
        return beside
    if missing == NOT_ADMIN and _told(missing, facts, given) and author_alone(facts, given, now):
        return missing
    return None


def _tell(decision: Decision, attempted: tuple[str | None, str | None]) -> dict[str, Any] | None:
    """What the device tells the task after this decision (module docstring, "Told"): the first event of `TELL_ORDER`
    the decision has - a waiting event only for the reason `_facts` found to tell (`Decision.waiting`), not for every
    audited one -, with the head key it concerns: an outcome (`merged`, `refused`, `stopped`) the head of its attempt
    (`attempted`, the state's head before the report's facts moved it to a newer head), a waiting event the head of the
    report's facts (the state holds its key); None without one."""
    found: dict[str, tuple[str | None, str | None]] = {
        name: (reason, code)
        for name, _attempt, reason, code in decision.events
        if name in TELL_ORDER and name != WAITING_EVENT
    }
    if decision.waiting is not None:
        found[WAITING_EVENT] = (decision.waiting, None)
    name = next((event for event in TELL_ORDER if event in found), None)
    if name is None:
        return None
    reason, code = found[name]
    # an outcome is taken only from a state row that holds or ordered its attempt, and the schema keeps both keys with
    # every attempt (`auto_merge_state_attempt`), so the head of an outcome is always known (`_merged`)
    state = cast(State, decision.state)
    head, sha = (state.head_key, state.head_sha) if name in (WAITING_EVENT, READIED, NOT_READY) else attempted
    # the head in the clear, which the device writes into the notice (ADR-1316 P5: it reads no head of its own)
    told: dict[str, Any] = {"event": name, "reason": reason, "code": code, "head_key": head, "head_sha": sha}
    if name == WAITING_EVENT and reason in READ_REASONS:
        told["detail"] = state.detail  # why the hub has no facts (module docstring, "Without facts")
    return told


def _write(
    connection: Connection, key: Key, before: State | None, after: State | None, now: datetime
) -> datetime | None:
    """Store the decided state; the row's `updated_at` afterwards: `now` when it was written, else as it was."""
    if after is not None and after.reason != NOT_ELIGIBLE and after.class_reason is not None:
        # the column is set only while the row waits `not_eligible` (ADR-1276), also after an outcome moved it on
        after = replace(after, class_reason=None)
    if after is None or (before is not None and before.values() == after.values()):
        return None if before is None else before.updated_at
    *values, detail, why, handed, untold, noted, withheld = after.values()
    connection.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, attempt, refusals,"
        " restarted, classed, dispatched, method, readied, told_key, ordered, head_sha, reason_detail, class_reason,"
        " handed, untold, noted, withheld, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = EXCLUDED.state, reason = EXCLUDED.reason,"
        " head_key = EXCLUDED.head_key, facts_key = EXCLUDED.facts_key, attempt = EXCLUDED.attempt,"
        " refusals = EXCLUDED.refusals, restarted = EXCLUDED.restarted, classed = EXCLUDED.classed,"
        " dispatched = EXCLUDED.dispatched, method = EXCLUDED.method, readied = EXCLUDED.readied,"
        " told_key = EXCLUDED.told_key, ordered = EXCLUDED.ordered, head_sha = EXCLUDED.head_sha,"
        " reason_detail = EXCLUDED.reason_detail, class_reason = EXCLUDED.class_reason,"
        " handed = EXCLUDED.handed, untold = EXCLUDED.untold, noted = EXCLUDED.noted, withheld = EXCLUDED.withheld,"
        " updated_at = EXCLUDED.updated_at",
        (
            *key,
            *values,
            None if detail is None else Jsonb(detail),
            why,
            handed,
            None if untold is None else Jsonb(untold),
            noted,
            withheld,
            now,
        ),
    )
    return now


def _stored(
    connection: Connection,
    link: Link,
    before: State | None,
    after: State | None,
    *,
    now: datetime,
    prefetched: Prefetched,
) -> datetime | None:
    """`_write` of a decision, which notes whose link says something new (`Prefetched.renamed`)."""
    said, says = (
        None if state is None else (state.state, state.reason, state.class_reason) for state in (before, after)
    )
    if said != says:
        prefetched.renamed.add((link.org_id, link.wg_id))
    return _write(connection, (str(link.wg_id), link.epoch, link.tag), before, after, now)


def _audit(
    connection: Connection,
    link: Link,
    scope: Scope,
    event: Event,
    *,
    facts: Facts | None,
    now: datetime,
    read: dict[str, Any] | None = None,
) -> None:
    """The row `pr.auto_merge` of one event; `read` the detail of a reason without facts (`reads`), flat as every
    audit detail (`READ_AUDIT`)."""
    name, attempt, reason, code = event
    detail: dict[str, Any] = {
        "epoch": link.epoch,
        "event": name,
        "attempt": None if attempt is None else str(attempt),
        "reason": reason,
    }
    detail["code"] = code
    if reason in READ_REASONS:
        # why the hub has no facts (module docstring, "Without facts"): metadata only - GitHub's message stays with the
        # state and the link's answer, never in the audit (02-data-model.md section 2.9)
        found = read or {}
        detail.update({f"read_{key}": found[key] for key in READ_AUDIT if key in found})
    if facts is not None:
        detail.update({flag: getattr(facts, flag) for flag in FACT_FLAGS})
        if link.merge_order is not None:
            # the person's merge order the link was decided under (ADR-1433): it stands for the class, which such a link
            # does not need, so a row keeps within `audit.chain.MAX_DETAIL_KEYS`
            detail["merge_order"] = str(link.merge_order)
        elif reason == NOT_ELIGIBLE:
            # why the head is in no class (ADR-1276); it stands for `change_class` (then `none` or not reported), so a
            # row keeps within `audit.chain.MAX_DETAIL_KEYS`
            detail["class_reason"] = class_reason(facts, asked=link.by_class)
        elif facts.change_class is not None:
            detail["change_class"] = facts.change_class  # the class the head was decided in (ADR-1276)
        detail.update({flag: getattr(facts, flag) for flag in FINISHED_FLAGS if getattr(facts, flag) is not None})
        if facts.merge_methods is not None:
            detail["merge_method"] = method_of(facts)  # the method the hub orders on these facts, null for none
    # kept for the report's one append when it runs inside `audit.chain.held` (`agent_hub.contexts.watch.report`),
    # appended at once otherwise
    hold(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub" if scope.device is None else "device",
            actor_id=scope.device,
            action=AUDIT,
            result="ok",
            org_id=link.org_id,
            wg_id=link.wg_id,
            task_id=link.task_id,
            session_id=scope.session_id,
            device_id=scope.device,
            target_kind="pr_link",
            target_id=link.tag,
            detail=detail,
        ),
    )


Runner = tuple[bool, int | None]
"""The reporting device's runner as a Ready reads it (`_runner`): whether it announced `ready.hub`, and the runner
version it reported (None: unknown, or no device)."""


@dataclass(frozen=True)
class Prefetched:
    """What the hub keeps of every candidate of one report, read once for all of them (`prefetch`): the kept facts of
    each link's core pull request at its current head and the rows `reads.reason_of` names a reason from."""

    kept: Mapping[Key, hubfacts.Kept]
    reads: Mapping[Key, reads.Read]
    waited: list[bool] = field(default_factory=list)
    """Filled once a hand-over of this report waited out `HAND_OVER_LOCK_TIMEOUT` (`_hand_over`): the report's later
    hand-overs then order nothing, so a report waits for a busy pull request at most once."""
    tried: list[bool] = field(default_factory=list)
    """One entry per hand-over this report tried (`_hand_over`, `HAND_OVERS_PER_REPORT`), a refused one included; a
    pull request another live request holds is known before a try (`held`), so it uses no turn of the report."""
    frozen: dict[UUID, bool] = field(default_factory=dict)
    """Whether an organization's merges are frozen, read at most once per report and organization (`_frozen`)."""
    judged: dict[str, bool] = field(default_factory=dict)
    """Whether the executor can pass a workgroup's own merge constraints at all (`constraints.judged`), read in one
    statement for every workgroup of the report's links at its first hand-over (`_judged`)."""
    causes: dict[UUID, wg_constraints.Cause] = field(default_factory=dict)
    """What the hub keeps of the workgroups that are not judged (`constraints.causes`), read in one statement for all
    of them at the report's first link that waits for it (`_cause`); empty while every workgroup is judged."""
    writable: list[frozenset[str] | None] = field(default_factory=list)
    """The organizations the hub's merge writer can write for now (`_writable`), read once per report from memory."""
    held: dict[UUID, dict[tuple[str, int], set[tuple[UUID | None, str]]]] = field(default_factory=dict)
    """The live merge requests on the report's pull requests by `(repo, number)`, as `(wg_id, idempotency_key)`, read at
    most once per report and organization (`_held`) and kept up to date by the report's own tries."""
    keys: tuple[Key, ...] = ()
    """The report's links, for the one read of the executor's requests (`executed_of`)."""
    executed: list[dict[Key, Executed]] = field(default_factory=list)
    """The executor's request of every handed attempt of the report (`Executed`) once `executed_of` read it: only when
    a link of the report is handed over, also while the hand-over is off and its links are let go, so a report without
    a handed link (every report while the executor never ran) reads nothing for it."""
    links: Mapping[Key, Link] = field(default_factory=dict)
    """Every link of the report as `links` reads it, in one statement for all of them (`prefetch`). `_LINKS` costs about
    1 ms to plan and 0.05 ms to run, and PostgreSQL plans it at every execution, prepared or not: read per item, it was
    about half of a report of 50 links (ADR-1191). `decide` takes a link from here and replaces the two parts the report
    itself changes before it decides the link (`_current`)."""
    locked: dict[Key, State | None] = field(default_factory=dict)
    """The auto-merge state of every link of the report, locked `FOR UPDATE` in one statement in the order of the keys
    (`_locked_many`), None for a link without one: `decide` takes it instead of locking the row itself (`_locked`).
    The report holds the audit lock from its start, so no writer of these rows commits in between."""
    fresh: frozenset[Key] = frozenset()
    """The links whose watch rows the report stored before this prefetch (`agent_hub.contexts.watch._batch`): their
    `ended` in `links` is current, so `_current` reads it from there instead of `_ENDED`."""
    hand_overs: int | None = None
    """The most hand-overs this round tries (`_hand_over`): None for a device's report, whose bound is
    `HAND_OVERS_PER_REPORT`; the hub's own bound per pass for its decision of finished links
    (`agent_hub.automerge.hubdecide.HAND_OVERS_PER_PASS`)."""
    runners: dict[UUID | None, tuple[frozenset[str], int | None]] = field(default_factory=dict)
    """The features the reporting device announced and the runner version it reported (`_announced`), read at most once
    per report in one statement: a report that tells `not_ready`, `UNREAD` or a reason of `FILE_HOLDS`, or decides a
    Ready, for many links probes the device once, not once per link (ADR-1191, #1939)."""
    looks: readying.Looks | None = None
    """The Ready reads of the report's links whose state marks a head readied, and of its drafts (`readying.Looks`,
    registered by `prefetch`): one statement per kind for all of them instead of up to four per link (ADR-1191,
    #1939)."""
    renamed: set[tuple[UUID, UUID]] = field(default_factory=set)
    """The organization and the workgroup of every link a decision of this round stored another state or reason of
    (`_stored`): after its commit a report wakes the job that shows it (`contexts.linkstates.wake_to_tell`)."""

    def executed_of(self, connection: Connection) -> dict[Key, Executed]:
        """The executor's requests of the report's handed attempts, read in one statement at the first handed link of
        the report (`_EXECUTED_MANY`) and kept for its later ones."""
        if not self.executed:
            self.executed.append(_executed_many(connection, self.keys))
        return self.executed[0]


Executed = tuple[UUID, str, str | None, bool, bool]
"""The executor's request of a handed attempt as the report read it: `(attempt, state, reason, cancel_requested,
base_taken)`, the last as `_BASE_TAKEN` says."""
STALE_HEAD = "stale_head"
"""The end of an executor's request whose pull request has another head by now."""
_BASE_TAKEN = (
    "CASE WHEN m.state = 'refused' AND m.reason = '" + STALE_HEAD + "' THEN EXISTS (SELECT 1 FROM hub.core_repo r"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = m.number"
    " JOIN hub.base_take t ON t.pull_id = p.id AND t.head_sha = m.head_sha"
    " WHERE r.org_id = m.org_id AND r.full_name = m.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " AND t.request_id = m.id AND t.state = 'sent' AND t.sent_at IS NOT NULL) ELSE false END"
)
"""Whether the request `m` ended because the hub itself merged the base into its head (`merging.basetake`): the call
for exactly this request and head was sent, and the hub knows of no refusal. A call whose answer was lost stays `sent`
(`basetake.settle`), so it counts as made although GitHub may have refused it. Asked only of a request that ended
`stale_head` (`CASE`): three probes by key, the repository by its name, the pull request by its number and the calls of
the head by `base_take_once`. A call that was never released for the send (no `sent_at`) moved no head."""
_EXECUTED_MANY = (
    "SELECT s.wg_id, s.epoch, s.tag, s.attempt, m.state, m.reason, m.cancel_requested, " + _BASE_TAKEN + ""
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) w(wg, epoch, tag)"
    " JOIN hub.auto_merge_state s ON s.wg_id = w.wg AND s.epoch = w.epoch AND s.tag = w.tag AND s.handed = s.attempt"
    " JOIN hub.merge_request m ON m.wg_id = s.wg_id AND m.actor_kind = 'hub'"
    " AND m.origin IN ('auto_merge', 'merge_order') AND m.idempotency_key = 'auto-' || s.attempt::text"
)
"""The executor's requests of the handed attempts of a report's links in one statement (`_executed`), by the unique key
of the hub's requests (`merge_request_key_hub`). An end the executor writes after this read is seen at the next report:
an ended request never comes back to life, so a read before the link's lock only defers an outcome."""


def _executed_many(connection: Connection, keys: tuple[Key, ...]) -> dict[Key, Executed]:
    """The executor's requests of the handed attempts of `keys` in one statement (`_EXECUTED_MANY`)."""
    rows = connection.execute(
        _EXECUTED_MANY,
        {
            "wgs": [wg for wg, _epoch, _tag in keys],
            "epochs": [epoch for _wg, epoch, _tag in keys],
            "tags": [tag for _wg, _epoch, tag in keys],
        },
    ).fetchall()
    return {(str(row[0]), int(row[1]), str(row[2])): (row[3], str(row[4]), *row[5:8]) for row in rows}


def prefetch(
    connection: Connection, keys: Iterable[Key], now: datetime, *, fresh: frozenset[Key] = frozenset()
) -> Prefetched:
    """The kept facts that are fresh at `now` (`hubfacts.fresh`), the reads, the links (`links`) and the locked states
    (`_locked_many`) of every link of a report in four statements and the JIT setting before the first
    (`hubfacts._NO_JIT`), whatever the number of links (ADR-1191: one
    statement per report instead of four per link); the executor's requests follow in one more only for a report with
    a handed link (`Prefetched.executed_of`). `fresh`: the links whose watch rows the report stored already."""
    wanted = list(dict.fromkeys(keys))
    kept = hubfacts.kept_many(connection, wanted, now, records=review_columns.records())
    locked = _locked_many(connection, wanted)
    return Prefetched(
        kept,
        reads.rows(connection, wanted),
        keys=tuple(wanted),
        links=links(connection, wanted),
        locked=locked,
        fresh=fresh,
        looks=_looks(kept, locked),
    )


def _looks(kept: Mapping[Key, hubfacts.Kept], locked: Mapping[Key, State | None]) -> readying.Looks:
    """The heads the report's links mark readied, registered for the report's Ready reads (`readying.Looks`, ADR-1191,
    #1939): a head the link is at for `_ready_failed`, another head for `_reverted`. The head of a draft the link does
    not mark is one whose tries may be used up (`_not_marked`). No statement of its own."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    looks = readying.Looks()
    for key, state in locked.items():
        found = kept.get(key)
        if found is None:
            continue
        pull = (UUID(str(found.repo_id)), int(found.number))
        marked = None
        if state is not None and state.readied is not None and state.head_sha is not None:
            if state.readied == state.head_key:
                marked = state.head_sha
                looks.heads.append((*pull, marked))
            else:
                looks.marks.append((*pull, state.head_sha, state.readied))
        if found.facts.get("draft") is True and marked != found.head_sha:
            looks.drafts.append((*pull, found.head_sha))
    return looks


_STATE_COLUMNS = (
    "state, reason, head_key, facts_key, attempt, refusals, updated_at, restarted, classed, dispatched, method,"
    " readied, told_key, ordered, reason_detail, head_sha, class_reason, handed, untold, noted, withheld"
)
"""The columns of `State`, in its order (`_locked`, `_locked_many`)."""
_LOCKED_MANY = (
    f"SELECT wg_id, epoch, tag, {_STATE_COLUMNS} FROM hub.auto_merge_state WHERE (wg_id, epoch, tag) IN"
    " (SELECT * FROM unnest(%s::uuid[], %s::int[], %s::text[]))"
    ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE'
)


def _locked_many(connection: Connection, keys: list[Key]) -> dict[Key, State | None]:
    """`_locked` of every link of `keys` in one statement, the rows locked in the order of their keys (`_LOCKED_MANY`):
    by each key as asked, None for a link without a state."""
    if not keys:
        return {}
    rows = connection.execute(
        _LOCKED_MANY, ([key[0] for key in keys], [key[1] for key in keys], [key[2] for key in keys])
    ).fetchall()
    found = {(str(row[0]), int(row[1]), str(row[2])): State(*row[3:]) for row in rows}
    return {key: found.get((str(UUID(key[0])), key[1], key[2])) for key in keys}


_ENDED = (
    "SELECT l.outcome IS NOT NULL OR w.state IS NOT DISTINCT FROM 'merged' FROM hub.pr_link l"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    " WHERE l.wg_id = %s AND l.epoch = %s AND l.tag = %s"
)
"""`Link.ended` of one link as `_LINKS` computes it, read by its primary key (`_current`)."""


def _current(connection: Connection, key: Key, prefetched: Prefetched, before: State | None) -> Link:
    """The link `decide` decides, as `links` reads it at this moment in the report's transaction: from the report's
    prefetch (`Prefetched.links`, which holds every candidate's link), with the two parts the report itself changes
    after that read taken anew - the auto-merge state, which `decide` has just locked (`before`, with `handed` from it
    as `_link` derives it), and `ended`, which reads the watch state the report wrote for this item just before
    (`_ENDED`). The other parts are those of the report's start, as its kept facts are (`hubfacts.kept_many`): a
    person's setting and release, a task's mode and state and a merge order are written by writers that audit, which
    cannot commit while the report holds the audit lock (`agent_hub.contexts.watch._lock`); the core pull state and its
    task links that a merge order's cover reads come from the hub's reader, whose commit during the report is seen at
    the next report, and the merge executor checks the exact head and assesses the request again before it merges
    (`agent_hub.merging.executor`)."""
    found = prefetched.links[key]
    ended = found.ended
    if key not in prefetched.fresh:  # the watch row was stored after the prefetch: read it anew
        ended = bool(cast(tuple[Any, ...], connection.execute(_ENDED, key).fetchone())[0])
    handed = before is not None and before.attempt is not None and before.handed == before.attempt
    return replace(found, state=before, ended=ended, handed=handed)


_EXECUTED = (
    "SELECT m.state, m.reason, m.cancel_requested, " + _BASE_TAKEN + " FROM hub.merge_request m WHERE m.wg_id = %s"
    " AND m.actor_kind = 'hub' AND m.origin IN ('auto_merge', 'merge_order') AND m.idempotency_key = %s"
)
"""The executor's request of an attempt (`_executed`), by the unique key of the hub's requests
(`merge_request_key_hub`)."""
STOPPED_BY_HUB = frozenset({"switch_off", "order_ended", "opt_out"})
"""The ends of an executor's request that refuse nothing about the head: the attempt is outdated and decided again. One
that gave way to the merge a person asked for (`merging.requests.SUPERSEDED`) is such an end too, unless a person had
cancelled it before (`cancel_requested`, `_executed`)."""
HEAD_REFUSALS = (
    frozenset({"github_refused", merging_policy.WORKFLOWS_REFUSED, STALE_HEAD, "base_mismatch", "not_open"})
    | merging_policy.HEAD_CRITERIA
    | merge_requests.BASE_ENDS
)
"""The ends of an executor's request that refuse exactly the head, as a device's refusal does - `stale_head` unless the
hub itself moved the head (`_BASE_TAKEN`), GitHub's refusal of a
workflow change for the missing permission `workflows` too, as `github_refused` before it (ADR-1759) -, the ends of a
base merge the hub could not finish (`merging.requests.BASE_ENDS`, ADR-1660 section 4) and the workgroup's own criteria
that refuse it on facts the hub read (`merging_policy.HEAD_CRITERIA`: `branch_protected`, `checks_not_green`,
`approvals_missing`, ADR-1316 D-7): the facts stay and the hub orders again on new ones (an approval, a green check);
every other end of the hub's side (a new policy version, an assessment without fresh facts,
`assessment_failed` with `facts_unread` or `merge_criteria`, a lagging reader) is unclear: counted against the head and
decided again, so `MAX_REFUSALS` bounds it. The refusal for `workflows` alone counts nothing (`Outcome.workflows`,
`_against_head`; Review 2 of #4187 at 0e71c55e, Review 1 of #4332 at 36cf67d7). Where the hub watches its grant
(`merging_policy.grant_watched`), no new facts of the same head order it again (`Outcome.lacking`, `LACKING_FACTS`),
only a new head or a newer verification that shows the grant (`automerge.granted`), at most once per verification,
which bounds it instead (Review 1 of #4187 at f012c1f7); elsewhere new facts of the head order it again (Review 2 of
#4187 at 515e2272)."""


def _key_of(attempt: UUID) -> str:
    return f"auto-{attempt}"


def _executed(
    connection: Connection,
    link: Link,
    state: State,
    *,
    gone: bool,
    known: Executed | None,
    unjudged: bool = False,
) -> Outcome | None:
    """The outcome of an attempt the hub's executor carries out (module docstring, "Executed by the hub"), None while
    its request waits or runs: `merged`; `outdated` after a stop that refuses nothing about the head (`STOPPED_BY_HUB`),
    after it gave way to the merge a person asked for (`merging.requests.SUPERSEDED`: while that request lives, `_held`
    orders nothing beside it, and once it ended without the merge the same facts are ordered again), after the hub's
    own merge of the base into the head (`_BASE_TAKEN`, `Outcome.base_taken`), or after attempts GitHub gave no
    clear answer to (`merging.requests.PASSING_ENDS`: a server error, a timeout, a rate limit); `outdated` counted
    against the head after its attempts ran out otherwise or for another stop of the hub's side (`UNCLEAR`); `refused`
    (`rights_denied`, the code a device names for a rule the head broke) for a refusal of exactly the head
    (`HEAD_REFUSALS`, the workgroup's criteria among them) and a person's cancel, also where a person's own merge then
    ended the cancelled request `superseded` (`merging.requests._end_stopped`). A cancel while the attempt's ground
    went (`gone`, `_gone`) is the hub's own stop (`_stopped`) and `outdated` like it, and so is the executor's
    `assessment_failed` while the link's workgroup is no longer judged (`unjudged`, `_judged`): the executor refused the
    workgroup's own constraints, not the head. `known`: the report's read of the request (`Prefetched.executed_of`),
    used when it names this attempt."""
    attempt = cast(UUID, state.attempt)
    if known is not None and known[0] == attempt:
        row: Sequence[Any] | None = known[1:]
    else:
        row = connection.execute(_EXECUTED, (link.wg_id, _key_of(attempt))).fetchone()
    if row is None or row[0] in ("queued", "running"):
        return None
    ended, reason = str(row[0]), row[1]
    if ended == MERGED:
        return Outcome(attempt, MERGED, None)
    taken = bool(row[3])
    of_no_head = taken or reason in STOPPED_BY_HUB or (reason == merge_requests.SUPERSEDED and not row[2])
    if of_no_head or (ended == "cancelled" and gone) or (unjudged and reason == "assessment_failed"):
        return Outcome(attempt, "outdated", None, base_taken=taken)
    if ended == "failed" and reason in merge_requests.PASSING_ENDS:
        # GitHub did not answer: the executor waited between its writes, and the next request does so again
        return Outcome(attempt, "outdated", None)
    if ended == "cancelled" or reason in HEAD_REFUSALS:
        # waiting for the grant only where the hub watches it (`merging_policy.grant_watched`): elsewhere nothing would
        # ever clear `LACKING_FACTS`, so the refusal keeps its facts and new ones order again (Review 2 of #4187)
        workflows = ended == "refused" and reason == merging_policy.WORKFLOWS_REFUSED
        lacking = workflows and merging_policy.grant_watched()
        return Outcome(attempt, "refused", "rights_denied", lacking=lacking, workflows=workflows)
    return Outcome(attempt, "outdated", UNCLEAR)


HAND_OVER_LOCK_TIMEOUT = "20ms"
"""The longest a report waits for a lock of the hub's merge queue when it hands an attempt over (`_hand_over`), at most
once per report (`Prefetched.waited`): ADR-1191's bound of the report route keeps room for it."""
HAND_OVERS_PER_REPORT = 2
"""The most hand-overs one report tries (`Prefetched.tried`): each costs a savepoint, the queue's checks, an insert and
an audit row, so a report of many finished links (the first after a freeze is lifted) would grow with them; the report's
later ordered links order nothing and are decided again at their next report (ADR-1191, the report route). A frozen
organization's links (`_frozen`) and the links of a pull request another live request holds (`_held`) try nothing and
use no turn; every try counts, a refused one as well, so nothing makes a report's tries grow with its links."""


def _frozen(connection: Connection, org: UUID, known: dict[UUID, bool]) -> bool:
    """Whether the organization's merges are frozen (`merging.freeze.frozen`), read once per report (`known`)."""
    if org not in known:
        known[org] = merge_freeze.frozen(connection, org)
    return known[org]


def _judged(connection: Connection, link: Link, memo: Prefetched) -> bool:
    """Whether the hub's executor can pass the link's workgroup's own merge constraints at all (ADR-1316 D-7,
    `mergepolicy.constraints.judged`): one statement per report for every workgroup of its links (`memo.keys`), kept in
    `Prefetched.judged` (ADR-1191)."""
    wg = str(link.wg_id)
    if wg not in memo.judged:
        wanted = {UUID(key[0]) for key in memo.keys} | {link.wg_id}
        found = {str(each) for each in wg_constraints.judged(connection, wanted)}
        memo.judged.update({str(each): str(each) in found for each in wanted})
    return memo.judged[wg]


def _cause(connection: Connection, link: Link, memo: Prefetched) -> str | None:
    """Why the hub keeps no current constraints of the link's workgroup that is not judged (`mergepolicy.kept`), None
    when it does and the settings themselves (passed verdicts, separate duties) leave the merge to a person. One
    statement per report for every such workgroup (`Prefetched.causes`)."""
    if link.wg_id not in memo.causes:
        unjudged = {UUID(wg) for wg, judged in memo.judged.items() if not judged}
        memo.causes.update(wg_constraints.causes(connection, unjudged | {link.wg_id}))
    cause = memo.causes[link.wg_id]
    return None if cause.state == wg_kept.CURRENT else cause.state


def _writable(link: Link, memo: Prefetched) -> bool:
    """Whether the hub's merge writer can write for the link's organization now (`merging_policy.hand_over_orgs`, the
    organizations of the shared provider while it is ready): the executor claims only their requests
    (`executor._BASES`), so a link of any other organization, or every link while the set is empty, waits
    `executor_unavailable` (`_not_handed`, WP-29a). Read once per report from memory (`Prefetched.writable`), no
    statement (ADR-1191)."""
    if not memo.writable:
        memo.writable.append(merging_policy.hand_over_orgs())
    orgs = memo.writable[0]
    return orgs is None or str(link.org_id).lower() in orgs


_HELD = (
    "SELECT repo, number, wg_id, idempotency_key FROM hub.merge_request WHERE org_id = %(org)s"
    " AND state IN ('queued', 'running')"
    " AND (repo, number) IN (SELECT * FROM unnest(%(repos)s::text[], %(numbers)s::int[]))"
    " UNION ALL SELECT m.repo, m.number, m.wg_id, m.idempotency_key FROM hub.merge_request m WHERE org_id = %(org)s"
    " AND origin = 'owner' AND (state IN ('merged', 'cancelled') OR reason = ANY(%(lasting)s::text[]))"
    " AND NOT " + merge_requests.GAVE_WAY + " AND (repo, number, head_sha) IN"
    " (SELECT * FROM unnest(%(repos)s::text[], %(numbers)s::int[], %(heads)s::text[]))"
)
"""The live requests (`merge_request_live`) of an organization on the pull requests of one report (`_held`), and the
hub's request of an owner's pull request that no task linked (`agent_hub.automerge.unlinked`) of exactly the head the
report has that merged, was cancelled or was refused for exactly the head (`HEAD_REFUSALS`, by
`merge_request_owner_head`): then a link that appears later orders nothing for that head; a refusal that passes holds
no link, and neither does one that gave way to the merge a person asked for (`merging.requests.GAVE_WAY`)."""


def _held(connection: Connection, link: Link, found: hubfacts.Kept, key: str, memo: Prefetched) -> bool:
    """Whether a live request other than the attempt's own (`key`) holds the link's pull request, so the hub's queue
    would refuse the try (`duplicate`, `merge_request_live`): one statement per report and organization for every pull
    request of the report (`Prefetched.held`), never one per link."""
    live = memo.held.get(link.org_id)
    if live is None:
        reported = (*memo.kept.values(), found)
        pulls = sorted({(kept.repo.lower(), kept.number, kept.head_sha) for kept in reported if kept.in_scope})
        rows = connection.execute(
            _HELD,
            {
                "org": link.org_id,
                "repos": [repo for repo, _number, _head in pulls],
                "numbers": [number for _repo, number, _head in pulls],
                "heads": [head for _repo, _number, head in pulls],
                "lasting": sorted(HEAD_REFUSALS),
            },
        ).fetchall()
        live = {}
        for repo, number, wg, held_key in rows:
            live.setdefault((str(repo), int(number)), set()).add((wg, str(held_key)))
        memo.held[link.org_id] = live
    return bool(live.get((found.repo.lower(), found.number), set()) - {(link.wg_id, key)})


def _taken_back(state: State | None) -> bool:
    """Whether the hub took the link's last order back (`_not_ordered`): waiting `outdated`, no attempt, no facts. The
    reason the hub's own pass named since says nothing of it (`name_wait`): the mark `OUTDATED` in `State.noted` turns
    the answer round, so it is always that of the last decision; a mark a previous hub left beside a reason of its own
    turns nothing (`_marked`)."""
    if state is None or (state.state, state.attempt, state.facts_key) != (WAITING, None, None):
        return False
    return (state.reason == OUTDATED) is not _marked(state)


def _rests(connection: Connection, link: Link, state: State | None, found: hubfacts.Kept, memo: Prefetched) -> bool:
    """Whether the link stays as it is during a freeze: the hub took the order of exactly this head back (`_taken_back`)
    and the organization's merges are still frozen (`_frozen`, the only statement, asked last)."""
    return (
        merging_policy.hands_over()
        and found.in_scope
        and _taken_back(state)
        and cast(State, state).head_key == hubfacts.head_key(found.repo_id, found.number, found.head_sha)
        and _frozen(connection, link.org_id, memo.frozen)
    )


def _not_ordered(decision: Decision, before: State | None, ordered: State, attempt: UUID) -> None:
    """Take back an attempt the hub could not hand over now (a freeze, a busy pull request, any other live request on
    it): no attempt, no event, and the link is decided again at its next report. A link this took back at its
    last report already keeps its row as it was (`before`), so repeated rounds write nothing, unless the hub's own pass
    named another reason since; the attempt the hub last ordered (`State.ordered`) stays either way."""
    decision.ordered = None
    decision.events = [event for event in decision.events if event[1] != attempt]
    if before is not None and before.reason == OUTDATED and _taken_back(before) and before.head_key == ordered.head_key:
        decision.state = before
        return
    decision.state = replace(
        ordered,
        state=WAITING,
        reason=OUTDATED,
        attempt=None,
        method=None,
        facts_key=None,
        ordered=None if before is None else before.ordered,
    )


EXECUTOR_UNAVAILABLE, OUT_OF_SCOPE, CONSTRAINTS_UNJUDGED = HAND_OVER
"""The reasons of a candidate whose attempt the hub cannot hand to its merge executor (`_not_handed`, WP-29a)."""


def _not_handed(
    decision: Decision, before: State | None, ordered: State, reason: str, cause: str | None = None
) -> None:
    """The attempt ordered now cannot go to the hub's merge executor for a reason that holds until something outside
    the link changes (`HAND_OVER`, WP-29a, RG-04): it is never handed to a device. The link waits with the reason, no
    attempt and no facts of one, so it is decided again at its next report; the attempt's own event goes, and the
    event `waiting` is audited only when the head, the reason or its `cause` (`_cause`, only with
    `constraints_unjudged`) is new to the head (`_repeats`), so a link that keeps waiting writes nothing (`_write`
    compares the row). The attempt the hub last ordered (`State.ordered`) stays as it was."""
    detail = None if cause is None else wg_kept.told(cause)
    attempt = ordered.attempt
    decision.ordered = None
    decision.events = [event for event in decision.events if event[1] != attempt]
    decision.state = replace(
        ordered,
        state=WAITING,
        reason=reason,
        attempt=None,
        method=None,
        facts_key=None,
        ordered=None if before is None else before.ordered,
        detail=detail,
    )
    waited = None if before is None else (before.state, before.reason, before.head_key, before.detail)
    if waited != (WAITING, reason, ordered.head_key, detail):
        named = _wait_key(reason, cause)
        noted = _with(_unmarked(_noted(before, ordered.head_key)), named)
        decision.state = replace(decision.state, noted=noted)
        if not _repeats(before, ordered.head_key, named):  # the hub's own pass may have named a hold in between
            decision.events.append((WAITING_EVENT, None, reason, cause))


def _unhandable(connection: Connection, link: Link, found: hubfacts.Kept, memo: Prefetched) -> str | None:
    """Why the hub's merge executor would never take the link's attempt now (`HAND_OVER`), None when it may: a
    repository outside the organization's authorized scope (it comes with the kept facts, `hubfacts.Kept`), an
    organization the executor's writer cannot write for now (from memory, before any statement), or a workgroup whose
    own constraints the executor would refuse every request of (ADR-1316 D-7, one statement per report)."""
    if not found.in_scope:
        return OUT_OF_SCOPE
    if not _writable(link, memo):
        return EXECUTOR_UNAVAILABLE
    if not _judged(connection, link, memo):
        return CONSTRAINTS_UNJUDGED
    return None


def _hand_over(
    connection: Connection,
    link: Link,
    decision: Decision,
    found: hubfacts.Kept,
    now: datetime,
    *,
    memo: Prefetched,
) -> None:
    """Give the attempt ordered now to the hub's merge executor (module docstring, "Executed by the hub"): a request of
    the hub's path (`auto_merge`, or `merge_order` under a person's order) pinned to the head, keyed by the attempt. A
    repository outside its organization's authorized scope, an organization the merge writer cannot write for now and
    a workgroup whose own constraints the executor cannot pass wait with their reason (`_not_handed`). A freeze, any
    other live request on the pull request or a busy pull request orders nothing this round (`_not_ordered`); any
    other refusal of the hub's own queue (facts that moved) is counted as unclear. Nothing is ever handed to a device
    (WP-29a, RG-04). `memo`: what the report keeps across its links (`Prefetched`)."""
    ordered = cast(State, decision.ordered)
    held = _unhandable(connection, link, found, memo)
    if held is not None:
        cause = _cause(connection, link, memo) if held == CONSTRAINTS_UNJUDGED else None
        _not_handed(decision, link.state, ordered, held, cause)
        return
    origin = "merge_order" if link.merge_order is not None else "auto_merge"
    attempt = cast(UUID, ordered.attempt)
    key = _key_of(attempt)
    if (
        memo.waited
        or len(memo.tried) >= (HAND_OVERS_PER_REPORT if memo.hand_overs is None else memo.hand_overs)
        or _frozen(connection, link.org_id, memo.frozen)
        or _held(connection, link, found, key, memo)
    ):
        # this report waited for a busy pull request already or tried its hand-overs, the organization's merges are
        # frozen, or another live request holds the pull request: no try, decided at the next report
        _not_ordered(decision, link.state, ordered, attempt)
        return
    memo.tried.append(True)
    holders = memo.held.setdefault(link.org_id, {}).setdefault((found.repo.lower(), found.number), set())
    previous = cast(tuple[Any, ...], connection.execute("SELECT current_setting('lock_timeout')").fetchone())[0]
    try:
        # the report's kept audit rows (`audit.chain.held`) never ride in the savepoint, and the queue's row of a try
        # the savepoint undoes is dropped with it (`held_within`)
        with held_within(connection), connection.transaction():
            # the report holds the audit lock: it waits for no other lock longer than `HAND_OVER_LOCK_TIMEOUT`, so a
            # person's request or the executor on the same pull request never waits for it crosswise
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (HAND_OVER_LOCK_TIMEOUT,))
            merge_requests.enqueue_automatic(
                connection,
                link.wg_id,
                origin=origin,
                repo=found.repo,
                number=found.number,
                base=found.base,
                head_sha=cast(str, ordered.head_sha),
                key=key,
                now=now,
                order=link.merge_order,
            )
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (previous,))
    except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
        memo.waited.append(True)
        _not_ordered(decision, link.state, ordered, attempt)  # the pull request is busy: decided at the next report
        return
    except HubError as error:
        reason = (error.detail or {}).get("reason")
        if reason == "frozen":
            memo.frozen[link.org_id] = True  # frozen since the report read it: its later links try nothing
        if reason == "duplicate":
            holders.add((None, ""))  # held since the report read it: the pull request's later links try nothing
        if reason in ("frozen", "duplicate"):
            # an emergency freeze orders nothing, and any other live request (a person's, another workgroup's, or the
            # hub's own still being let go) holds the pull request: decided again at the next report
            _not_ordered(decision, link.state, ordered, attempt)
            return
        decision.ordered = None
        _against_head(decision, ordered, Outcome(attempt, "outdated", UNCLEAR))
        return
    holders.add((link.wg_id, key))  # the request now holds the pull request for the report's later links
    decision.ordered = None  # the executor carries it out: the answer names no attempt
    decision.state = replace(ordered, handed=attempt)  # kept with the state: `Link.handed` at every later report


_STOP_QUEUED = (
    "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', updated_at = %(now)s, ended_at = %(now)s"
    " WHERE id = (SELECT id FROM hub.merge_request WHERE wg_id = %(wg)s AND actor_kind = 'hub'"
    " AND origin IN ('auto_merge', 'merge_order') AND idempotency_key = %(key)s AND state = 'queued'"
    " AND enqueued_at IS NULL AND attempts = 0 FOR UPDATE SKIP LOCKED) RETURNING " + merge_requests.COLUMNS
)
_STOP_LIVE = (
    "UPDATE hub.merge_request SET cancel_requested = true, updated_at = %(now)s"
    " WHERE id = (SELECT id FROM hub.merge_request WHERE wg_id = %(wg)s AND actor_kind = 'hub'"
    " AND origin IN ('auto_merge', 'merge_order') AND idempotency_key = %(key)s AND state IN ('queued', 'running')"
    " AND NOT cancel_requested FOR UPDATE SKIP LOCKED) RETURNING " + merge_requests.COLUMNS
)
"""The stops of a handed attempt (`_stopped`): a queued request that was never written (not in GitHub's merge queue, no
attempt) ends at once; any other live one is marked for the executor, which takes it out of the merge queue first or
reads whether an earlier unclear write merged it. A row the executor holds is
skipped (`SKIP LOCKED`), never waited for, and stopped at a later report."""


def _gone(link: Link, state: State, facts: Facts | None) -> bool:
    """Whether the ground of a handed attempt went (`_stopped`)."""
    moved = facts is not None and facts.facts_key != state.facts_key
    return not merging_policy.hands_over() or not link.candidate or state.restarted or moved


def _stopped(
    connection: Connection, link: Link, state: State, gone: bool, now: datetime, *, known: Executed | None
) -> Outcome | None:
    """Stop a handed attempt whose ground went (module docstring, "Executed by the hub"): the hand-over is off (the
    executor stopped, the shared provider is gone, D-7 is off), the link is no candidate any more (a person's `off`, a
    closed task, the workgroup's switch), a person's setting restarted it, the hub's fresh facts of the link are
    other ones than those the attempt was ordered on (an approval dismissed, a named check red, the quiet time not
    over), or the link's workgroup is no longer judged (`_judged`: no current or a disputed kept row, passed verdicts
    or separate duties; read in `decide` with the report's one read). The outcome `outdated` when the request ended
    now; None while the executor still has to let it go, and `decide` then keeps the attempt for its outcome only
    (`State.restarted`), so the executor's end of it never counts against the head. Only the executor lets a written
    request go (one counted or in a merge queue): while it does not run (switched off, without the shared provider)
    such a link stays `merging`, which is why the runbook `auto-merge.md` drains them first.
    `known`: the report's read of the request (`Prefetched.executed_of`); a request it read as marked already costs no
    statement, and one it read as running is only marked (ADR-1191: a drain adds no statements per report)."""
    if not gone:
        return None
    read = known if known is not None and known[0] == state.attempt else None
    if read is not None and read[3]:
        return None  # marked at an earlier report: only the executor ends it
    values = {"wg": link.wg_id, "key": _key_of(cast(UUID, state.attempt)), "now": now}
    if read is None or read[1] != "running":
        ended = connection.execute(_STOP_QUEUED, values).fetchone()
        if ended is not None:
            merge_requests.audit(connection, ended, "cancel", now=now, actor=None)
            return Outcome(cast(UUID, state.attempt), "outdated", None)
    marked = connection.execute(_STOP_LIVE, values).fetchone()
    if marked is not None:
        merge_requests.audit(connection, marked, "cancel", now=now, actor=None)
    return None


SETTLED: dict[Key, tuple[Any, ...]] = {}
"""The links of this process whose last decision was a wait of `HAND_OVER` (`_settle`), with what that decision rested
on: the state row's `updated_at` and reason, the build time of the kept facts, the head, the person's merge order,
whether the link is decided by its class, the two holds of `agent_hub.automerge.holds`, whether the pull request comes
from an admin or an owner (`agent_hub.automerge.owners`) and the setting of the merge
(`agent_hub.automerge.mergerules`). Memory only, no statement (ADR-1191); a miss decides the link in full."""
SETTLED_MAX = 20_000
"""The memory bound of the hub process for the remembered waits of `_settled` (`tests/platform/fixed_limits.json`:
`rate`, the protection of one process): at the bound the memory is emptied, and its links are decided in full again at
their next report (a miss only costs the full decision, never a wrong one)."""


def _mark(link: Link, found: hubfacts.Kept) -> tuple[Any, ...]:
    """What a wait of `HAND_OVER` rests on besides the state row (`SETTLED`)."""
    head = hubfacts.head_key(found.repo_id, found.number, found.head_sha)
    # these change without a new build: a label, an earlier pull request that is merged, closed or reopened, a role and
    # the setting of the merge
    from_admin, follows = found.facts.get(admins.FROM_ADMIN) is True, found.facts.get(mergerules.KEY)
    from_owner = found.facts.get(owners.FROM_OWNER) is True
    return (
        found.built_at,
        head,
        link.merge_order,
        link.by_class,
        from_admin,
        from_owner,
        *holds.held(found.facts),
        follows,
    )


def _settle(key: Key, state: State | None, stamp: datetime | None, link: Link, found: hubfacts.Kept | None) -> None:
    """Remember a decision that ended in a wait of `HAND_OVER` on facts of a known build (`SETTLED`), forget any
    other; `stamp`: the state row's `updated_at` after the decision (`_write`)."""
    if state is None or state.state != WAITING or state.reason not in HAND_OVER or stamp is None:
        SETTLED.pop(key, None)
        return
    # a reason the hub's pass named over an order taken back is no decision yet (`State.noted`)
    if found is None or found.built_at is None or OUTDATED in (state.noted or ()):
        SETTLED.pop(key, None)
        return
    if len(SETTLED) >= SETTLED_MAX and key not in SETTLED:
        SETTLED.clear()
    SETTLED[key] = (stamp, state.reason, *_mark(link, found))


def _settled(
    connection: Connection,
    key: Key,
    link: Link,
    state: State | None,
    found: hubfacts.Kept,
    *,
    memo: Prefetched,
    now: datetime,
) -> bool:
    """Whether the link still waits for the hand-over with nothing new to decide (WP-29a): its last decision was that
    wait (`SETTLED`), its state row, the build of its kept facts, its head, its merge order and its class mode are the
    same, it names no conditions of its own (approvals, named checks, a quiet time: their facts are not in the build),
    and the same obstacle still holds (`_unhandable`, or the hand-over off), so deciding its facts again would decide
    the same wait. Any change, a new build of the facts above all, decides the link in full, so a shown reason is never
    older than the build it was decided on."""
    cached = SETTLED.get(key)
    if cached is None or state is None or state.state != WAITING or state.reason not in HAND_OVER:
        return False
    if cached != (state.updated_at, state.reason, *_mark(link, found)):
        return False
    conditions = link.conditions
    if conditions.github_approvals or conditions.checks or conditions.quiet_minutes:
        return False
    if not merging_policy.hands_over():
        return state.reason == EXECUTOR_UNAVAILABLE
    same = _unhandable(connection, link, found, memo) == state.reason
    if not same or state.reason != CONSTRAINTS_UNJUDGED:
        return same
    # the same reason for another cause (a dispute after a lost publication) names another repair
    cause = _cause(connection, link, memo)
    return state.detail == (None if cause is None else wg_kept.told(cause))


def _holds_draft(state: State | None, read: reads.Read) -> bool:
    """Whether the state names what holds the draft (`conditions.DRAFT_NAMED`) of exactly the head the reader shows; a
    conflict only while the reader's row still shows one."""
    if state is None or state.state != WAITING or state.reason not in DRAFT_NAMED:
        return False
    if state.reason == CONFLICT and read.conflict is not True:
        return False
    return state.head_sha is not None and state.head_sha == read.head_sha


def _seen(facts: Facts, read: reads.Read | None) -> Facts:
    """The facts with what the reader's row says of a conflict now (`Facts.conflict`, shown only): it knows of one
    before the facts are built again."""
    return replace(facts, conflict=read is not None and read.conflict is True)


def _not_marked(
    connection: Connection,
    org: UUID,
    kept: hubfacts.Kept,
    facts: Facts,
    before: State | None,
    *,
    now: datetime,
    looks: readying.Looks | None,
) -> str | None:
    """Why the hub does not mark a finished draft ready although nothing on the head holds it
    (`conditions.ready_wanted`), in place of the shown reason `draft`, which promises that it does: a person's hold as
    the Ready rule reads it (`readying.HELD`, ADR-1905: no review comment ends it), a draft hold or an approval policy
    the hub could not read, on which that rule refuses (`readying.refusal_of`: `facts_unavailable`,
    `review_unreadable`), no writer for the organization now (`readying.writes_for`, memory only), or every try of the
    head ended without the write (`readying.MAX_ATTEMPTS`; the last one that still runs or wrote is no end, whichever
    link of the pull request asked for it). None while the hub does mark it ready. `before` is the state the decision
    began with. Shown only: `_readied` and `_ready_failed` decide with the same reads. One statement, the attempts of
    the head, and those of `failed` once the tries are used up; `looks` reads them once for every draft of a report."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    hold = draft_hold.hold_for(kept.facts.get(hubfacts.READY_HOLD))
    if hold == "held":
        return READY_HELD
    read = hold == "none" and facts.draft_hold == "none" and kept.facts.get(hubfacts.REVIEW2_MODEL_READ) is True
    if not read:
        return READY_UNREAD
    if not readying.writes_for(org):
        return NO_READY_WRITER
    pull = (kept.repo_id, kept.number, kept.head_sha)
    marked = before is not None and before.readied == facts.head_key
    if not marked and readying.attempts(connection, *pull, looks=looks) < readying.MAX_ATTEMPTS:
        return None
    # the last try may still run, also one another link of the pull request asked for: this link is not marked then
    if readying.failed(connection, *pull, now, looks=looks) in (None, readying.ORPHANED):
        return None
    return READY_ENDED if readying.attempts(connection, *pull, looks=looks) >= readying.MAX_ATTEMPTS else None


def _draft_shown(
    connection: Connection,
    link: Link,
    kept: hubfacts.Kept,
    facts: Facts,
    before: State | None,
    *,
    now: datetime,
    looks: readying.Looks | None,
) -> str:
    """The reason a draft shows: what holds it (`conditions.draft_reason`), else why the hub does not mark it ready all
    the same (`_not_marked`), else `draft`. What the hub could not read is no hold by itself: a draft hold it could not
    read names no person, and while the approval policy does not load every base counts as one of a release rule, which
    names no release. Then what else holds the draft is shown first, and `READY_UNREAD` without any. Shown only: every
    decision takes `facts` as they are."""
    known = facts
    if facts.draft_hold == "unavailable":
        known = replace(known, draft_hold="none")
    if kept.facts.get(hubfacts.REVIEW2_MODEL_READ) is False:
        known = replace(known, base_release_rule=False)
    shown = draft_reason(known, link.conditions, now)
    if shown != DRAFT:
        return shown
    return _not_marked(connection, link.org_id, kept, facts, before, now=now, looks=looks) or DRAFT


def name_wait(
    connection: Connection, key: Key, before: State | None, *, now: datetime, known: Prefetched, tried: bool = False
) -> bool:
    """Name why the link waits, without a device's report (ADR-695, addendum of 2026-12-31): the hub's own pass keeps no
    decision that is only a wait (`hubdecide._decide_one`), so the reason it would show was lost with it. Stores the
    reason (with `constraints_unjudged` its cause as well, `_cause`), the head and nothing else of `before`, the state
    the caller locked: no mark that a task was told, no Ready, no start of the checks and no attempt; the facts of a
    refused attempt stay. An audit row only for a reason, with its cause, the head has none of yet (`State.noted`; a
    report may add another, `_repeats`); a refused attempt is audited as such already, an order taken back never is.
    Nothing without fresh facts, for a link that is no candidate or awaits an outcome, for one at rest during a freeze
    (`_rests`), which no report decides either, and nothing is written while the reason stays. For a head that misses
    nothing the caller says whether its pass just tried it and ordered nothing (`tried`): then the reason is why the hub
    cannot hand it over, else `outdated` as a report leaves it (`_not_ordered`); without a try the pass is about to
    decide it. What the next decision rests on never changes: `State.noted` marks where the shown reason says something
    else about an order taken back than the row did (`_taken_back`). `known`: what the hub keeps of the link
    (`prefetch`). Whether something was written."""
    kept, found = known.kept.get(key), known.links.get(key)
    if kept is None or found is None:
        return False
    link = _of_pull(replace(found, state=before), kept)
    if not link.candidate or link.outcome_pending:
        return False
    if before is not None and before.reason == OUTDATED and _rests(connection, link, before, kept, known):
        return False
    facts = hubfacts.facts_of(kept, link.conditions, records=kept.in_scope and review_columns.records())
    facts = _seen(facts, known.reads.get(key))
    state = replace(before or State(WAITING), classed=link.by_class)
    after = _at_head(state, facts)
    missing = first_missing(facts, link.conditions, now, enabled=link.enabled, account=link.account)
    why = None
    if missing == DRAFT:
        reason = _draft_shown(connection, link, kept, facts, before, now=now, looks=known.looks)
    elif missing is not None:
        reason = missing
        why = class_reason(facts, asked=link.by_class) if missing == NOT_ELIGIBLE else None
    elif _refused_on(after, facts):
        reason = _ended_as(state)
    elif tried:
        reason = _unhandable(connection, link, kept, known) or OUTDATED
    else:
        return False
    # the cause of a wait for the workgroup's constraints is part of the wait, as a report leaves it (`_not_handed`)
    cause = _cause(connection, link, known) if reason == CONSTRAINTS_UNJUDGED else None
    detail = None if cause is None else wg_kept.told(cause)
    shown = (state.head_key, state.reason, state.class_reason)
    if shown == (facts.head_key, reason, why) and (reason != CONSTRAINTS_UNJUDGED or state.detail == detail):
        return False
    noted = _noted(state, facts.head_key)
    wait = _wait_key(reason, why or cause)
    named = reason in (REFUSED, OUTDATED) or wait in noted
    if not named:
        noted = _with(noted, wait)
    if (reason == OUTDATED) is not (_taken_back(before) and state.head_key == facts.head_key):
        noted = _with_mark(noted, wait)
    after = replace(after, state=WAITING, reason=reason, class_reason=why, detail=detail, noted=noted or None)
    _write(connection, key, before, after, now)
    SETTLED.pop(key, None)  # the pass's decision just undone has the same stamp: the next report decides in full
    if not named:
        _audit(connection, link, Scope(None, None), (WAITING_EVENT, None, reason, cause), facts=facts, now=now)
    return True


def _decided(
    connection: Connection,
    key: Key,
    link: Link,
    decision: Decision,
    *,
    now: datetime,
    prefetched: Prefetched,
) -> Facts | None:
    """Decide a candidate that waits for no outcome (`decide`) on the hub's own facts of its core pull request while
    they are fresh (ADR-1316 P5, `hubfacts.fresh`; a device's facts are never taken any more, whatever an older runner
    reports), and hand an ordered attempt to the hub's executor (`_hand_over`); the facts decided on, None without."""
    found = prefetched.kept.get(key)
    memo = prefetched
    if found is not None and _rests(connection, link, decision.state, found, memo):
        # the hub took the order of this head back and the organization's merges are still frozen: the link stays as
        # it is, without deciding its facts again at every report (ADR-1191, the report route); a new head is decided
        return None
    if found is not None and _settled(connection, key, link, decision.state, found, memo=memo, now=now):
        # the link waits for the hand-over on the same build of its facts and the same obstacle holds: the same wait
        # again, without deciding its facts at every report (ADR-1191, the report route)
        return None
    # the class of the head is the hub's own as well (`hubfacts.head_class`), for every link (ADR-1276); with the switch
    # `records_decide` the reviews are those of the review columns (`review_columns`), in scope only: `found.in_scope`
    records = found is not None and found.in_scope and review_columns.records()
    facts = None if found is None else hubfacts.facts_of(found, link.conditions, records=records)
    unread = None
    drafted: Drafted | None = None
    if found is None or facts is None:
        read = prefetched.reads.get(key, reads.NOT_TIED)
        unread = reads.reason_of(read, ordered=link.merge_order is not None)
        if unread[0] == DRAFT and _holds_draft(decision.state, read):
            # the reader's row knows only that it is a draft: what held this head by its last facts stays shown until
            # the facts are built again. The hub reads the pull request, so the marks of the hub's pass are used up: a
            # reason without facts is news again (`_without_facts`)
            held = cast(State, decision.state)
            decision.state = replace(held, noted=_unmarked(held.noted or []) or None)
            decision.missing = DRAFT
            return None
    else:
        facts = _seen(facts, prefetched.reads.get(key))
        drafted = partial(_draft_shown, connection, link, found, now=now, looks=prefetched.looks)
    _facts(decision, link, facts, now, unread, records=records, drafted=drafted)
    if decision.ordered is not None:
        # an attempt goes only to the hub's merge executor, never to a device (WP-29a, RG-04); `_facts` orders only on
        # facts, so `found` is there
        if merging_policy.hands_over():
            _hand_over(connection, link, decision, cast(hubfacts.Kept, found), now, memo=memo)
        else:
            _not_handed(decision, link.state, decision.ordered, EXECUTOR_UNAVAILABLE)
    return facts


def _of_pull(link: Link, kept: hubfacts.Kept | None) -> Link:
    """The link with what the setting of its pull request's repository and base adds to the conditions
    (`selfmerge.review2_after`)."""
    if kept is None or not selfmerge.review2_after(kept.facts, kept.base):
        return link
    return replace(link, conditions=replace(link.conditions, review2_after=True))


def decide(
    connection: Connection,
    key: Key,
    report: Report,
    scope: Scope,
    *,
    now: datetime,
    prefetched: Prefetched,
) -> tuple[dict[str, Any], list[str]]:
    """The decision on the `auto_merge` of one report item (module docstring) inside the report's transaction, which
    holds the audit lock already: `(answer, events)` - the answer's `auto_merge` and the events to count.
    `prefetched`: the report's kept facts, reads, links and locked states of all its candidates (`prefetch`)."""
    # the state the report locked for the link, taken once: a link the report names twice reads its own write the
    # second time (`_locked`)
    before = prefetched.locked.pop(key) if key in prefetched.locked else _locked(connection, key)
    link = _of_pull(_current(connection, key, prefetched, before), prefetched.kept.get(key))
    decision = Decision(before, [])
    reported = report.attempt
    if link.handed and before is not None and before.attempt is not None:
        # an attempt the hub's executor carries out: its outcome is the executor's, never a device's; it is stopped
        # when its ground went (`_stopped`)
        found = prefetched.kept.get(key)
        records = found is not None and found.in_scope and review_columns.records()
        gone = _gone(
            link, before, None if found is None else hubfacts.facts_of(found, link.conditions, records=records)
        )
        # the workgroup's own constraints are no longer ones the executor can pass (ADR-1316 D-7, `_judged`): a ground
        # that went as well, read once per report with the hand-over's read (`Prefetched.judged`)
        # the merge writer cannot write for the link's organization any more (`_writable`): the executor never claims
        # its request, so it is a ground that went like an unjudged workgroup, read from memory
        unjudged = not gone and not (_writable(link, prefetched) and _judged(connection, link, prefetched))
        gone = gone or unjudged
        executed = prefetched.executed_of(connection).get(key)
        reported = _executed(connection, link, before, gone=gone, known=executed, unjudged=unjudged)
        if reported is None:
            reported = _stopped(connection, link, before, gone, now, known=executed)
            if reported is None and gone and not before.restarted:
                # the hub asked the executor to let the request go: the link keeps the attempt for its outcome only
                # (`restarted`), so its end is the hub's own stop at every later report, also once the ground is back
                decision.state = replace(before, restarted=True)
    known = reported is not None and reported.outcome == MERGED and ordered_here(before, reported.id)
    ended = reported is not None and _outcome(decision, reported, ordered=known)
    # the head of a reported outcome, by its key and in the clear
    attempted = (None, None) if decision.state is None else (decision.state.head_key, decision.state.head_sha)
    link = replace(link, state=decision.state)
    facts: Facts | None = None
    if not ended and link.candidate:
        current = decision.state
        if current is None or current.state != MERGING:
            facts = _decided(connection, key, link, decision, now=now, prefetched=prefetched)
            kept, looks = prefetched.kept.get(key), prefetched.looks
            _reverted(connection, decision, kept, now, looks)
            _ready_failed(
                connection,
                decision,
                kept,
                now,
                device=scope.device,
                facts=facts,
                conditions=link.conditions,
                looks=looks,
                prefetched=prefetched,
            )
            _readied(connection, decision, before, kept, now, device=scope.device, looks=looks, prefetched=prefetched)
            link = replace(link, state=decision.state)
    if (
        decision.state is not None
        and decision.state.reason not in READ_REASONS
        and decision.state.reason != CONSTRAINTS_UNJUDGED
        and decision.state.detail is not None
    ):
        # a detail goes only with a reason without facts (module docstring, "Without facts") and with the wait for the
        # workgroup's constraints, whose cause it names (`_not_handed`)
        decision.state = replace(decision.state, detail=None)
        link = replace(link, state=decision.state)
    tell = _tell(decision, attempted) if link.task_open else None  # a closed task is told nothing
    if tell is not None and not _words(connection, scope.device, tell, prefetched):
        # a runner before WP-29b words `not_ready` as its own failed call with the merge account (ask an admin for
        # `Pull requests: write`, "does not try again"), which is wrong for the hub's Ready: such a device is told
        # nothing of it, the event stays audited (Review 1 of #1939). An older runner drops a waiting reason it has no
        # text for, so it gets no notice and nothing is marked told: the first report of a runner that words the reason
        # tells it (ADR-4767). For `UNREAD` it is told the reason that stands behind it, in the words it has
        tell = _behind(decision, tell)
    if tell is not None and tell["reason"] == "guard" and facts is not None and facts.guard_source is not None:
        # the source of a red guard in the hub's own facts, which the device words (it reads no facts of its own)
        tell["guard_source"] = facts.guard_source
    # the notice of an outcome the hub took itself: kept by its own pass, handed over by a report (`State.untold`); the
    # link's view and audit read nothing of it, so `link` keeps its state. A device that could not open the link hands
    # no tell to the session: its report is no hand-over and keeps the notice like the hub's own pass
    delivers = scope.device is not None and not report.unopened
    tell = _handed_tell(decision, tell, reported=delivers, task_open=link.task_open)
    if _mark_told(decision, tell, delivers=delivers):
        link = replace(link, state=decision.state)
    stamp = _stored(connection, link, before, decision.state, now=now, prefetched=prefetched)
    # a wait for the hand-over is remembered with what it rests on (`_settled`); a stamp of a write this transaction
    # rolls back matches no row read later (`name_wait` forgets it), so it only costs a full decision
    _settle(key, decision.state, stamp, link, prefetched.kept.get(key))
    detail = None if decision.state is None else decision.state.detail
    for event in decision.events:
        _audit(connection, link, scope, event, facts=facts, now=now, read=detail)
    shown = view(link)
    head_sha = None if decision.state is None else decision.state.head_sha
    answer = {
        "state": shown["state"] or WAITING,
        "reason": shown["reason"] if link.wanted or link.by_class else None,
        # never an order to a device (WP-29a, RG-04): an attempt goes only to the hub's merge executor (`_decided`)
        "attempt": None,
        "dispatch": None
        if decision.dispatch is None
        else {"head_key": decision.dispatch, "head_sha": head_sha, "workflow": DISPATCH_WORKFLOW},
        # WP-29b of ADR-1932: the hub writes Ready itself (`_readied`); only where it cannot write for the organization
        # a runner of version 7 or later without `ready.hub` gets the order it got before (`orders_ready`, ADR-1932)
        "ready": {"head_key": decision.ready, "head_sha": head_sha}
        if decision.ready is not None and decision.ready_by_device
        else None,
        "tell": tell,
    }
    return answer, [event[0] for event in decision.events]


UNTOLD_EVENTS = frozenset({MERGED, STOPPED, "refused"})
"""The outcomes whose notice the hub keeps when it takes them in its own pass (`State.untold`, `_handed_tell`)."""


def _behind(decision: Decision, tell: dict[str, Any]) -> dict[str, Any] | None:
    """What a runner without words for `tell` (`_words`) is told in its place: for `UNREAD` the reason that stands
    behind it (`Decision.unread`), for everything else nothing."""
    if tell["event"] != WAITING_EVENT or decision.unread is None:
        return None
    return {**tell, "reason": decision.unread}


def _mark_told(decision: Decision, tell: dict[str, Any] | None, *, delivers: bool) -> bool:
    """Mark a waiting tell as told (`State.told_key`), so the same head and reason is told only once; a reason without
    facts is told once per change of the reason instead (`_facts`). Only a report whose device opens the link hands the
    tell to the session (`delivers`): a report of `unopened` and the hub's own pass mark nothing told, so the notice
    comes with the next report that delivers it (Review 2 of #4109, finding A). The mark names `UNREAD` also where an
    older runner was told the reason behind it (`Decision.unread`), but for a withheld one (`Decision.withheld`), which
    that runner heard in its own name. Whether the state changed."""
    if not delivers or tell is None or tell["event"] != WAITING_EVENT or tell["reason"] in READ_REASONS:
        return False
    state = cast(State, decision.state)
    reason = tell["reason"] if decision.unread is None or decision.withheld else UNREAD
    decision.state = replace(state, told_key=told_key_of(tell["head_key"], reason, state.told_key))
    return True


def _handed_tell(
    decision: Decision, tell: dict[str, Any] | None, *, reported: bool, task_open: bool
) -> dict[str, Any] | None:
    """The tell of the decision once the notice of an outcome the hub took itself is accounted for (`State.untold`,
    amendment of 2026-12-28 to ADR-695 section 10 point 9). The hub's own pass (`reported` false: no device), like the
    report of a device that could not open the link (`Report.unopened`: it hands no tell to the session), has
    nobody who tells the task: the notice of an outcome it took (`UNTOLD_EVENTS`) is kept with the state instead, a
    newer one replacing a kept one of the same or a lower rank of `TELL_ORDER` (the task learns the newest outcome, a
    `stopped` before the refusals that led to it). A device's report hands a kept notice over as its tell and clears
    it, so it reaches the session exactly once: when the report has no tell of its own or only a waiting reason, which
    is then told at the next report (its `told_key` is not set); a report with an outcome, a Ready or a failed Ready of
    its own tells that one and keeps the notice for the next report, but drops it when its own outcome is of the same
    or a higher rank. A closed task is told nothing, and its kept notice goes."""
    state = decision.state
    if state is None:
        return tell
    if not reported:
        kept = state.untold
        if (
            tell is not None
            and tell["event"] in UNTOLD_EVENTS
            and (kept is None or TELL_ORDER.index(tell["event"]) <= TELL_ORDER.index(str(kept.get("event"))))
        ):
            decision.state = replace(state, untold=dict(tell))
        return tell
    untold = state.untold
    if untold is None:
        return tell
    if not task_open:
        decision.state = replace(state, untold=None)
        return tell
    if tell is not None and tell["event"] != WAITING_EVENT:
        rank = TELL_ORDER.index(str(untold.get("event")))
        if tell["event"] in UNTOLD_EVENTS and TELL_ORDER.index(tell["event"]) <= rank:
            # the report's own outcome is newer and of the same or a higher rank: an old refusal is never told after
            # a later merge
            decision.state = replace(state, untold=None)
        return tell
    decision.state = replace(state, untold=None)
    return dict(untold)


def _knows_hub_ready(connection: Connection, device: UUID | None, prefetched: Prefetched) -> bool:
    """The watching device announced `ready.hub` (WP-29b), so it words the hub's `not_ready` tells (one probe of the
    device's primary key, only for such a tell or a Ready, and at most once per report: `_runner`)."""
    return _runner(connection, device, prefetched)[0]


def _words(connection: Connection, device: UUID | None, tell: Mapping[str, Any], prefetched: Prefetched) -> bool:
    """The watching device has the right text for the `tell`: for `not_ready` only when it knows the hub's Ready
    (`_knows_hub_ready`), for a waiting reason of `FILE_HOLDS` only when it announced `hold.files` and for `UNREAD` only
    when it announced `notice.checks_unread` (read only for such a reason, at most once per report: `_announced`), for
    everything else always."""
    from agent_hub.device.features import CHECKS_UNREAD, HOLD_FILES  # noqa: PLC0415 - kept local like `readying`

    if tell["event"] == NOT_READY:
        return _knows_hub_ready(connection, device, prefetched)
    if tell["event"] != WAITING_EVENT or tell["reason"] not in (*FILE_HOLDS, UNREAD):
        return True
    needed = CHECKS_UNREAD if tell["reason"] == UNREAD else HOLD_FILES
    return needed in _announced(connection, device, prefetched)[0]


def _runner(connection: Connection, device: UUID | None, prefetched: Prefetched) -> Runner:
    """Whether the reporting device announced `ready.hub` and the runner version it reported (`_announced`)."""
    from agent_hub.device.features import READY_HUB  # noqa: PLC0415 - kept local like `readying`

    features, version = _announced(connection, device, prefetched)
    return READY_HUB in features, version


def _announced(
    connection: Connection, device: UUID | None, prefetched: Prefetched
) -> tuple[frozenset[str], int | None]:
    """The features the reporting device announced and the runner version it reported, in one statement
    (`features.features_and_version`, a probe of the primary key), read at most once per report
    (`Prefetched.runners`); without a device (the hub's own decision, `hubdecide`) neither, and nothing is read."""
    from agent_hub.device.features import features_and_version  # noqa: PLC0415 - kept local like `readying`

    if device not in prefetched.runners:
        prefetched.runners[device] = (frozenset(), None) if device is None else features_and_version(connection, device)
    return prefetched.runners[device]


def orders_ready(version: int | None) -> bool:
    """Auto-merge may hand the `ready` order to a device whose runner is of `version` (ADR-1932, amendment of
    2026-12-22 point 3): only from `policy.GATE_WORK_MINIMUM`, read at the call, whose own Ready rule takes the hub's
    Review 2 model (`review2_models`); never to an unknown version (None) or one below it, whose rule would judge
    Review 2 with the base's `review2_model` (`_readied`)."""
    return version is not None and version >= policy.GATE_WORK_MINIMUM


READY_CODES = {"stale": "merge_outdated"}
"""The code a `not_ready` tell names by the outcome of the hub's Ready (`readying.failed`): `merge_outdated` when the
pull request or the hub's facts no longer allowed it, `upstream_error` for every other (`refused:<code>`, `failed`,
`expired`), as the contract's codes of a tell go."""


READY_STOPPED = STOPPED
"""The reason of the `not_ready` tell after `readying.MAX_ATTEMPTS` hub Ready intents of one head ended without the
write: auto-merge wants no further one for the head, a person marks it ready (`_ready_failed`)."""
WRITER_UNAVAILABLE = NO_READY_WRITER
"""The reason of the `not_ready` tell of a finished draft whose watching device announced `ready.hub`, or runs a runner
below `policy.GATE_WORK_MINIMUM` (`orders_ready`), while the hub has no writer for the organization: audited once per
head (told only to a device that announced `ready.hub`), a person marks it ready, and the hub writes it itself once it
can (`_readied`, `readying.ORPHANED`)."""
READY_HELD = "draft_hold"
"""The reason of the `not_ready` tell of a finished draft a person's draft hold keeps a draft (ADR-1905: only a
person's Ready ends it; the hub reads the hold without bots and apps, `readying.HELD`): told once per head."""


READY_REVERTED = "ready_reverted"
"""The reason of the `not_ready` tell of a pull request the hub set back to draft because its Ready reached a newer head
than the one it decided (`readying.revert`, ADR-1298): told once; the new head needs its own reviews."""


def _reverted(
    connection: Connection,
    decision: Decision,
    kept: hubfacts.Kept | None,
    now: datetime,
    looks: readying.Looks | None = None,
) -> None:
    """The compensation of a Ready that reached a newer head (`readying.revert`, Review 1 of #1939 and of 8340779): only
    for a link whose state marks another head readied than its current one. The mark stays while the answer is `OPEN`
    (it cannot be told yet, also while the compensation waits for its write; `revert` bounds it by
    `store.LIVE_WINDOW`) and is dropped on a conclusive one, so the task is told once (`NOT_READY` with
    `READY_REVERTED`, audited) when the compensation - recorded by the job from GitHub's answer or by this fallback -
    was written back to draft (`done`); one that ended without its write is told nothing."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    state = decision.state
    if state is None or kept is None or state.readied is None or state.readied == state.head_key:
        return
    if state.head_sha is None:
        return
    found = readying.revert(
        connection, kept.repo_id, kept.number, state.head_sha, readied=state.readied, now=now, looks=looks
    )
    if found == readying.OPEN:
        return
    decision.state = replace(state, readied=None)
    if found == readying.REVERTED:
        decision.events.append((NOT_READY, None, READY_REVERTED, None))


def _ready_failed(
    connection: Connection,
    decision: Decision,
    kept: hubfacts.Kept | None,
    now: datetime,
    *,
    device: UUID | None,
    facts: Facts | None,
    conditions: Conditions,
    prefetched: Prefetched,
    looks: readying.Looks | None = None,
) -> None:
    """The Ready of the head the state marks `readied` (auto-merge's own, or a session's accepted by H3e,
    `readying.record`) did not happen (WP-29b, Review 2 of #1939; `readying.failed`), decided on the `facts` and the
    link's `conditions` of this decision:

    - a hub Ready ended without the write (its outcome, `expired`, or a claim without an outcome, `unsettled`): the task
      is told (`NOT_READY`, audited) and the mark is dropped, so the decision wants the Ready again and the hub records
      a new attempt (`readying.ordered`) - after `readying.MAX_ATTEMPTS` of the head it records none any more, and the
      tell of the last one names `READY_STOPPED`, once, because the mark is never set again for that head by
      auto-merge. The hub's own decision without a device (`hubdecide`) has nobody who tells the task: before the
      bound it wants the Ready again at once, but only while the facts still want it (`conditions.ready_wanted`;
      otherwise the mark stays and a later pass looks again), and its audited `READIED` names the code of the attempt
      before; the last failure it leaves to a device's report. A Ready that failed for a reason that passes by itself
      (`readying.passes`) is no attempt: once its wait ended it is wanted again in the same way, also in a device's
      report, whose task is told of the new attempt but of no failure, unless the facts no longer want it;
    - no hub Ready of the head at all while the reader's row still shows the open draft at that head and the hub can
      write it now (`orphaned`: an older hub's order to a device of WP-29b, which writes no Ready, or a Ready the hub
      had no writer for): wanted again in this decision only when the reporting device announced `ready.hub` or its
      runner is below `policy.GATE_WORK_MINIMUM` (`orders_ready`: it was handed no order, `_readied`) - a runner from
      version 7 before WP-29b carried out the order itself and stays untouched -, once recorded the rule above bounds
      it.

    Read with the report's other marked heads (`looks`: `NEWEST`, `SHOWN` and the counts after a failure, one
    statement each for the whole report), and one probe of the device's primary key for an orphaned head (`_runner`,
    once per report), only while the state marks the head readied. A hub's own decision without a device
    (`hubdecide`) wants no orphaned head again: no device announced `ready.hub` for it."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    state = decision.state
    if state is None or kept is None or state.readied is None or state.readied != state.head_key:
        return
    if state.head_sha is None or decision.ready is not None:
        return
    found = readying.failed(connection, kept.repo_id, kept.number, state.head_sha, now, looks=looks)
    if found is None:
        return
    missing = decision.missing or state.reason  # never the hold a draft shows in its place
    if found == readying.ORPHANED:
        hub_ready, version = _runner(connection, device, prefetched)
        if device is None or (not hub_ready and orders_ready(version)):
            # a runner from version 7 before WP-29b carried out the order itself (and told its own failure):
            # untouched, nothing is wanted again for that head (Review 2 of #1939, item 3)
            return
        decision.ready = state.head_key
        decision.events.append((READIED, None, missing, None))
        return
    attempted = readying.attempts(connection, kept.repo_id, kept.number, state.head_sha, looks=looks)
    exhausted = attempted >= readying.MAX_ATTEMPTS
    code = READY_CODES.get(found, "upstream_error")
    if not exhausted and (device is None or readying.passes(found)):
        wanted = facts is not None and ready_wanted(facts, conditions, now, missing)
        if wanted:
            decision.ready = state.head_key
            decision.events.append((READIED, None, missing, code))
        if wanted or device is None:
            return
    decision.state = replace(state, readied=None)
    reason = READY_STOPPED if exhausted else None
    decision.events.append((NOT_READY, None, reason, code))


def _readied(
    connection: Connection,
    decision: Decision,
    before: State | None,
    kept: hubfacts.Kept | None,
    now: datetime,
    *,
    device: UUID | None,
    prefetched: Prefetched,
    looks: readying.Looks | None = None,
) -> None:
    """The Ready the decision wants (module docstring, "Ready") is written by the hub itself (WP-29b of ADR-1932): its
    `ready` intent of the mode `hub` for exactly the head (`agent_hub.operations.readying.ordered`, carried out by
    `agent_hub.prflow.ready`), and no device is ordered. Where the hub cannot write for the organization now and the
    reporting device did not announce `ready.hub` - a runner without the raise file `ADR-1939.json`, which still judges
    Ready with its own rule - the decision keeps the device's order as before WP-29b (`Decision.ready_by_device`), but
    only for a runner from `policy.GATE_WORK_MINIMUM` (`orders_ready`), whose rule takes the hub's Review 2 model
    (ADR-1932, amendment of 2026-12-22 point 3). A runner below it, or of an unknown version, gets no order: as for a
    runner of WP-29b, the mark stays and `not_ready` with `WRITER_UNAVAILABLE` is audited once per head (a person marks
    it ready; such a runner, which would word the tell as its own failed call, is told nothing of it,
    `_knows_hub_ready`), and once the hub can write, the head is wanted again (`_ready_failed`).
    Otherwise, when nothing is recorded - no kept facts of the link, no open draft at that head in the reader's row or
    a refusal of the hub's Ready rule - the decision forgets the Ready (its `readied` head and its event), so the next
    report wants it again. The device's features and runner version are read in one statement, only where the hub
    cannot write, and once per report (`_runner`)."""
    from agent_hub.operations import readying  # noqa: PLC0415 - `operations` reaches this module through its imports

    if decision.ready is None:
        return
    state = cast(State, decision.state)
    head_sha = state.head_sha
    outcome = readying.NOT_NOW
    if kept is not None and head_sha is not None:
        outcome = readying.ordered(connection, kept.repo_id, kept.number, head_sha, head_key=decision.ready, now=now)
    if outcome == readying.RECORDED:
        if looks is not None:
            # the new intent changes what a later link of the same pull request reads in this report
            looks.forget(cast(hubfacts.Kept, kept).repo_id, cast(hubfacts.Kept, kept).number)
        return
    if outcome == readying.NO_WRITER:
        hub_ready, version = _runner(connection, device, prefetched)
        if not hub_ready and orders_ready(version):
            # a runner from version 7 before WP-29b: its order and its own rule with the hub's Review 2 model
            decision.ready_by_device = True
            return
        # a runner of WP-29b writes no Ready, and a runner below `GATE_WORK_MINIMUM` gets no gate work (ADR-1932), and
        # the hub cannot write for the organization now: the mark stays, so the task is told once per head that a
        # person marks it ready (`WRITER_UNAVAILABLE`); once the hub can write, the head without a hub Ready is wanted
        # again (`readying.ORPHANED`, `_ready_failed`)
        decision.events = [event for event in decision.events if event[0] != READIED]
        decision.events.append((NOT_READY, None, WRITER_UNAVAILABLE, None))
        decision.ready = None
        return
    if outcome == readying.HELD:
        # a person's draft hold stands (ADR-1905: only a person's Ready ends it; bots and apps hold nothing): the mark
        # stays and the task is told once per head that a person marks it ready (`READY_HELD`), never a silent stall;
        # a head marked before (wanted again as orphaned) is told nothing more
        decision.events = [event for event in decision.events if event[0] != READIED]
        if before is None or before.readied != state.head_key:
            decision.events.append((NOT_READY, None, READY_HELD, None))
        decision.ready = None
        return
    decision.state = replace(state, readied=None if before is None else before.readied)
    decision.events = [event for event in decision.events if event[0] != READIED]
    decision.ready = None


# ---------------------------------------------------------------------------------------------- the person's records


def _release(connection: Connection, wg: UUID) -> dict[str, Any]:
    row = connection.execute(
        "SELECT enabled, identity_id, set_by, set_at FROM hub.auto_merge_release WHERE wg_id = %s", (wg,)
    ).fetchone()
    if row is None:  # on without a row, with no merge account (module docstring, "Records")
        return {"enabled": True, "identity_id": None, "set_by": None, "set_at": None}
    return {
        "enabled": bool(row[0]),
        "identity_id": None if row[1] is None else str(row[1]),
        "set_by": str(row[2]),
        "set_at": format_time(row[3]),
    }


def release(connection: Connection, user: UUID, wg: UUID) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/auto-merge`."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    return _release(connection, wg)


def _merge_account(connection: Connection, identity_id: UUID, org: UUID, wg: UUID) -> bool:
    """A company GitHub record of the organization enabled for the workgroup (ADR-681, ADR-113)."""
    row = connection.execute(
        "SELECT 1 FROM hub.credential c JOIN hub.github_enablement e ON e.identity_id = c.id AND e.wg_id = %s"
        " WHERE c.id = %s AND c.kind = 'github' AND c.owner_kind = 'org' AND c.owner_id = %s",
        (wg, identity_id, org),
    ).fetchone()
    return row is not None


def set_release(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    enabled: bool,
    identity_id: UUID | None,
    now: datetime,
    effects: Effects | None = None,
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/auto-merge` (an admin of the organization, not on an archived workgroup). What the lists
    show of the workgroup's links and the figures change in this transaction
    (`agent_hub.contexts.linkstates.renew_auto`), whose lock is taken before the audit lock; `effects` takes the frame
    that says so (`linkstates.tell`), none for a request that changes nothing."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this module

    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden")
    if identity_id is not None and not _merge_account(connection, identity_id, org, wg):
        raise HubError("request_invalid", detail={"pointers": ["/identity_id"]})
    current = connection.execute(
        "SELECT enabled, identity_id FROM hub.auto_merge_release WHERE wg_id = %s FOR UPDATE", (wg,)
    ).fetchone()
    stored = (True, None) if current is None else (bool(current[0]), current[1])  # without a row: the shown default
    if stored == (enabled, identity_id):
        unchanged()
        return _release(connection, wg)
    connection.execute(
        "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, identity_id, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled,"
        " identity_id = EXCLUDED.identity_id, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        (wg, org, enabled, identity_id, user, now),
    )
    linkstates.hold(connection, wg)
    linkstates.renew_auto(connection, wg)
    if effects is not None:
        linkstates.tell(connection, wg, effects)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT_RELEASE,
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="workgroup",
            target_id=str(wg),
            detail={"enabled": enabled, "identity_id": None if identity_id is None else str(identity_id)},
        ),
    )
    return _release(connection, wg)


def restarts(state: State | None) -> bool:
    """A person's setting starts the link afresh (`set_link`): stopped, an open attempt (kept for the report only until
    its outcome is taken, `restarted`), or a refusal of the current head (refusals counted, or the facts of a refused
    attempt kept: a waiting link keeps `facts_key` only after a refusal and after the hub's own merge of the base,
    `_outcome`); a merged link stays merged, and
    an attempt restarted already is restarted once."""
    if state is None or state.state == MERGED or state.restarted:
        return False
    return state.state != WAITING or state.refusals > 0 or state.facts_key is not None


_TAKE_BACK = (
    "UPDATE hub.pr_link_auto_merge os SET setting = %(setting)s, set_by = %(user)s, set_at = %(now)s"
    " FROM (SELECT st.epoch, st.tag FROM hub.pr_link g CROSS JOIN LATERAL ("
    + merge_requests.TIE
    + ") mp(repo_id, number) CROSS JOIN LATERAL "
    + merge_requests.settings_of("mp.repo_id", "mp.number")
    + " st WHERE g.wg_id = %(wg)s AND g.epoch = %(epoch)s AND g.tag = %(tag)s AND st.wg_id = %(wg)s"
    " AND st.setting = 'off') k JOIN hub.pr_link ol ON ol.wg_id = %(wg)s AND ol.epoch = k.epoch AND ol.tag = k.tag"
    " WHERE os.wg_id = ol.wg_id AND os.epoch = ol.epoch AND os.tag = ol.tag AND os.setting = 'off'"
    " AND (os.epoch, os.tag) <> (%(epoch)s, %(tag)s)"
    " RETURNING os.epoch, os.tag, ol.task_id, os.conditions"
)
"""A person's `on` or `inherit` of a link takes back every `off` of the other links of the same pull request in the same
workgroup (`PULL_OFF`): an `off` holds for the pull request, so the person's newer word for it holds for it as well, and
the agent tool's `pr auto-merge ... inherit`, which sets the task's newest link, frees a pull request an older link
held. An `off` of a link of another workgroup stays, also for an admin, who may set that one as well: the setting names
one workgroup. The pull request of the set link is the one it is tied to (`merging.requests.TIE`), also by its watch
row alone, as the link shows the `off` it takes back. The other links are found by the pull request as the hold finds
them (`merging.requests.settings_of`), so every `off` that holds it is taken back, also one of a link known by its
watch row alone."""
_TAKE_BACK_NAMED = (
    "WITH me AS MATERIALIZED (SELECT * FROM hub.pr_link WHERE wg_id = %(wg)s AND epoch = %(epoch)s AND tag = %(tag)s),"
    # `said`: the one pull request its group is, none where names or ties contradict each other
    " said AS MATERIALIZED (SELECT x.org_id, x.repo, x.number FROM me CROSS JOIN LATERAL "
    + merge_requests.LINK_PULL.format(link="me")
    + " x),"
    # `pull`: the one pull request the link is, else the one its own tie says whatever the names of its group say
    " pull AS MATERIALIZED (SELECT * FROM said UNION ALL SELECT x.org_id, x.repo, x.number FROM me CROSS JOIN LATERAL "
    + merge_requests.OWN_TIE.format(link="me")
    + " x(org_id, repo, number) WHERE NOT EXISTS (SELECT 1 FROM said)),"
    " named AS MATERIALIZED (SELECT nb.wg_id, nb.epoch, nb.tag FROM pull JOIN hub.pr_link_pull nb"
    " ON nb.repo = pull.repo AND nb.number = pull.number AND nb.org_id = pull.org_id AND nb.wg_id = %(wg)s),"
    # `roots`: the groups marked same of the link, of those named links and of the links tied to the pull request
    " roots AS MATERIALIZED (SELECT coalesce(same_epoch, epoch) AS epoch, coalesce(same_tag, tag) AS tag FROM me UNION"
    " SELECT coalesce(nl.same_epoch, nl.epoch), coalesce(nl.same_tag, nl.tag) FROM named"
    " JOIN hub.pr_link nl USING (wg_id, epoch, tag)"
    " UNION SELECT coalesce(tl.same_epoch, tl.epoch), coalesce(tl.same_tag, tl.tag) FROM pull CROSS JOIN LATERAL "
    + merge_requests.TIED_LINKS.format(pull="pull")
    + " tl WHERE tl.wg_id = %(wg)s),"
    " members AS MATERIALIZED (SELECT r.epoch AS root_epoch, r.tag AS root_tag, g.epoch, g.tag, n.org_id, n.repo,"
    " n.number FROM roots r CROSS JOIN LATERAL "
    + held.MEMBERS.format(wg="%(wg)s", root="(r.epoch, r.tag)")
    + " LEFT JOIN hub.pr_link_pull n ON n.wg_id = g.wg_id AND n.epoch = g.epoch AND n.tag = g.tag),"
    # `other`: the groups with a link named as or tied to another pull request, whose unnamed links may be that one's
    " other AS MATERIALIZED (SELECT m.root_epoch, m.root_tag FROM members m LEFT JOIN pull"
    " ON pull.org_id = m.org_id AND pull.repo = m.repo AND pull.number = m.number"
    " WHERE m.repo IS NOT NULL AND pull.repo IS NULL UNION SELECT r.epoch, r.tag FROM roots r CROSS JOIN pull"
    " WHERE EXISTS (SELECT 1 FROM members m WHERE m.root_epoch = r.epoch AND m.root_tag = r.tag AND m.repo IS NULL)"
    " AND "
    + held.TIED.format(wg="%(wg)s", root="(r.epoch, r.tag)", pull="pull.org_id, pull.repo, pull.number").replace(
        "{newest}", merge_requests.NEWEST_ROW.format(alias="t", wg="g.wg_id", epoch="g.epoch", tag="g.tag")
    )
    # or, while the link is no pull request for certain, with links tied to more than one
    + " IS FALSE UNION SELECT r.epoch, r.tag FROM roots r WHERE NOT EXISTS (SELECT 1 FROM pull) AND "
    + held.TIED_APART.format(wg="%(wg)s", root="(r.epoch, r.tag)").replace(
        "{newest}", merge_requests.NEWEST_ROW.format(alias="t", wg="g.wg_id", epoch="g.epoch", tag="g.tag")
    )
    + ")"
    " UPDATE hub.pr_link_auto_merge os SET setting = %(setting)s, set_by = %(user)s, set_at = %(now)s"
    " FROM (SELECT epoch, tag FROM named UNION SELECT tl.epoch, tl.tag FROM pull JOIN hub.core_repo tr"
    " ON tr.org_id = pull.org_id AND tr.full_name = pull.repo CROSS JOIN LATERAL "
    + merge_requests.settings_of("tr.id", "pull.number")
    + " tl WHERE tl.setting = 'off' AND tl.wg_id = %(wg)s"
    " UNION SELECT m.epoch, m.tag FROM members m WHERE m.repo IS NULL"
    " AND (m.root_epoch, m.root_tag) NOT IN (SELECT root_epoch, root_tag FROM other)) k"
    " JOIN hub.pr_link ol ON ol.wg_id = %(wg)s AND ol.epoch = k.epoch AND ol.tag = k.tag"
    " WHERE os.wg_id = ol.wg_id AND os.epoch = ol.epoch AND os.tag = ol.tag AND os.setting = 'off'"
    " AND (EXISTS (SELECT 1 FROM pull WHERE "
    + merge_requests.tie_allows("os", "pull")
    + ") OR (os.repo_id IS NULL AND NOT EXISTS (SELECT 1 FROM pull))) AND (os.epoch, os.tag) <> (%(epoch)s, %(tag)s)"
    " RETURNING os.epoch, os.tag, ol.task_id, os.conditions"
)
"""`_TAKE_BACK` for the links the hub's records tie to no core pull request (a repository outside the core list, or a
link known by its name alone), or to exactly this one (`merging.requests.tie_allows`, as it holds): a link named as this
pull request and tied to another one keeps its `off`, which is that one's. The word reaches those named as the same pull
request (`pr_link_pull_number`) - a link without a name is the one the links marked same with it agree on, by their
names or else by their ties (`merging.requests.LINK_PULL`) -, those tied to it from that time, with or without a name
(`merging.requests.settings_of`), and the unnamed ones marked same with the link or with one of those (`pr_link_root`).
Where the names of a group marked same contradict each other, or the hub's own records tie the group to another pull
request or to more than one, the word for the link reaches no other pull request: a link without a name or a tie of its
own (`merging.requests.OWN_TIE`) then names none, and the unnamed links of that group keep their `off` (Review 2 of
#4723). An unnamed link that only shares the task keeps its `off`, since it may be another pull request's
(`merging.requests.OUTSIDE_OFF`); a person sets that link itself, or names it first."""


def _take_back_offs(
    connection: Connection, key: Key, user: UUID, setting: str, now: datetime
) -> list[tuple[int, str, UUID, Any]]:
    """Take back the `off` of the other links of the pull request in the workgroup (`_TAKE_BACK`, then
    `_TAKE_BACK_NAMED`): `(epoch, tag, task, conditions)` of each."""
    wg, epoch, tag = key
    params = {"setting": setting, "user": user, "now": now, "wg": wg, "epoch": epoch, "tag": tag}
    rows = [
        row for statement in (_TAKE_BACK, _TAKE_BACK_NAMED) for row in connection.execute(statement, params).fetchall()
    ]
    return [(int(row[0]), str(row[1]), cast(UUID, row[2]), row[3]) for row in rows]


def set_link(
    connection: Connection,
    user: UUID,
    wg: UUID,
    epoch: int,
    tag: str,
    *,
    setting: str,
    conditions: Conditions | None,
    now: datetime,
    session: bool = False,
    touched: list[tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` (a person with `wg:write` or an active admin of the
    organization, `agent_hub.merging.grants.may_ask`, as for a merge request). The setting replaces the previous one;
    `conditions` replace the stored ones, None keeps them (the agent tool sends none without a condition option, the
    web always sends them, `{}` clears them). A person's setting starts the link afresh (`waiting`, no
    attempt, no refusals, no facts of a refused attempt) when the hub stopped it (three refusals) or when it holds a
    refusal of the current head (`restarts`): the person decided again, and the hub decides on the next facts. A link
    that waits for the outcome of an attempt keeps that attempt for the report only (`restarted`, module docstring "A
    person's setting"): the device may have merged it already, so it is never ordered again and its outcome is taken
    when reported - `merged` ends auto-merge of the link, a refusal or an outdated attempt starts it afresh then. The
    same setting and conditions of a link that holds none of these (or whose attempt was restarted already) change
    nothing. A `session` (an agent whose pairing belongs to a session, ADR-695 section 1) may only set `off` without
    conditions - anything else is `403 mode_needs_instruction`, as a session's working mode - and restarts nothing.
    A person's `on` or `inherit` also takes back the `off` of every other link of the same pull request in the
    workgroup (`_TAKE_BACK`), each audited as that link's setting: an `off` holds for the pull request
    (`PULL_OFF`). The hold `held:opt_out` of a pull request outside the core list that no `off` holds any more ends in
    the same transaction (`merging.requests.RELEASE`); where it ends none, who can merge one held for another reason
    follows a changed setting there (`records.outside_follow.FOLLOW`). The caller announces either and wakes the job
    that writes the rest at once (`records.outside_hold`). It ends the wait of the pull request for a person as well
    (`agent_hub.personwaits.end`), also when the setting stays as it is.
    The changed links go into `touched`: the caller stores what the lists show of them and the figures after the commit,
    when the audit lock is not held any more (`agent_hub.contexts.linkstates.store_later`), and asks the job for the
    other links of the pull request, which show its setting too (`agent_hub.contexts.linkstates.SETTINGS`)."""
    merge_grants.require_ask(connection, wg, user)
    found = connection.execute(
        "SELECT task_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s FOR KEY SHARE", (wg, epoch, tag)
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    if session and (setting != OFF or conditions is not None):
        raise HubError("mode_needs_instruction")
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # the report's order (module)
    key: Key = (str(wg), epoch, tag)
    stored = connection.execute(
        "SELECT setting, conditions FROM hub.pr_link_auto_merge WHERE wg_id = %s AND epoch = %s AND tag = %s"
        " FOR UPDATE",
        key,
    ).fetchone()
    state = _locked(connection, key)
    if conditions is None:  # none sent: the stored conditions stay (none without a row)
        conditions = conditions_of(None if stored is None else stored[1])
    wanted = conditions_json(conditions)
    changed = stored is None or (stored[0], stored[1]) != (setting, wanted)
    restart = not session and restarts(state)
    if changed:
        connection.execute(
            "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET"
            " setting = EXCLUDED.setting, conditions = EXCLUDED.conditions, set_by = EXCLUDED.set_by,"
            " set_at = EXCLUDED.set_at",
            (*key, setting, Jsonb(wanted), user, now),
        )
    if restart:
        current = cast(State, state)
        # an attempt whose outcome is pending stays, for the report only: the device may have merged it already
        fresh = State(
            WAITING,
            head_key=current.head_key,
            dispatched=current.dispatched,
            readied=current.readied,
            told_key=current.told_key,
            ordered=current.ordered,
            untold=current.untold,
            withheld=current.withheld,
        )
        _write(connection, key, state, replace(current, restarted=True) if current.state == MERGING else fresh, now)
    taken_back = [] if session or setting == OFF else _take_back_offs(connection, key, user, setting, now)
    freed = not session and setting != OFF
    if freed or changed:
        org = rights.wg_org(connection, wg)
        # outside the core list the hold it ends goes with it, before any build
        ended = freed and connection.execute(merge_requests.RELEASE, {"org": org}).rowcount
        if not ended:  # and who can merge one held for another reason, else by the job the ended hold wakes
            from agent_hub.records import outside_follow  # noqa: PLC0415 - it imports the merging area, which has this

            outside_follow.follow(connection, org)
    # a person's `on` or `inherit` is the word that ends the wait for a person as well (`agent_hub.personwaits`)
    woken = (
        not session and setting != OFF and personwaits.end(connection, wg=wg, epoch=epoch, tag=tag, user=user, now=now)
    )
    link = links(connection, [key])[key]
    if not changed and not restart and not taken_back and not woken:
        unchanged()
        return view(link)
    if touched is not None:
        touched += [(epoch, tag), *((other[0], other[1]) for other in taken_back)]
    # the `off` of another link of the pull request that a person's setting took back, audited as that link's own
    written = [(*other[:3], conditions_of(other[3])) for other in taken_back]
    if changed or restart or woken:  # the end of a wait is a write of its own
        written.append((epoch, tag, link.task_id, conditions))
    append_audits(
        connection,
        [
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action=AUDIT_SETTING,
                result="ok",
                org_id=link.org_id,
                wg_id=wg,
                task_id=its_task,
                target_kind="pr_link",
                target_id=its_tag,
                detail={
                    "epoch": its_epoch,
                    "setting": setting,
                    "github_approvals": asked.github_approvals,
                    "checks": len(asked.checks),
                    "quiet_minutes": asked.quiet_minutes,
                },
            )
            for its_epoch, its_tag, its_task, asked in written
        ],
    )
    return view(link)
