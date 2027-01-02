"""The hub decides the model access of a session (KONZEPT E-73, ADR-818 sections 1 to 4 and 8).

`decide(connection, session_id, now, trigger=..., catalog=..., root_key=...)` answers, in the caller's transaction,
which model access a session placed on a device runs on - the **kind** and, within the organization's subscriptions,
**which one** -, keeps the answer as the session's current access order (`hub.session_access`), appends the decision
with every candidate to the log (`hub.access_decision`, never deleted, E-66) and writes the log line `access.chosen`
(the logger of `scheduler.placed`). `decide_placed` is the same for the callers that get no configuration - the
placement of a main session (`agent_hub.sessions.lifecycle.place`) and the creation of a child session
(`agent_hub.operations.children.create_child`) -, with what `agent_hub.scheduler.settings` bound.

**The runner carries the order out** (ADR-818 sections 5 and 7; all six steps of section 14 are built). The runner
of a device that announced the feature `model.access_order` gets the order (`orders`: `sessions[].access` of
`GET /v1/device/state` and `child_access` of the registration answer of `subagent.request`) and chooses nothing
itself - it holds no walk, no ranking and no marks any more; an order made for such a device is recorded as applied
(`applied` true) and is a placement that counts for the later choices. An order for a runner from before this
decision, which does not announce the feature, is recorded as not applied: that runner still chooses itself, among
rows the one rule bounds, and its order counts for no later choice. When a device announces the feature for the
first time the hub decides again for its live sessions (`adopt`), and each keeps the access it actually runs on
(`_running`). The hub keeps the limits of the accesses itself (`agent_hub.models.limits`, `hub.access_limit`) from
what the runners observe, and every reader - this decision, "My subscriptions" and the model picker - reads them
through the same functions (`quotas.further_usage`, `quotas.own_release`). `decide_again` decides again for the sessions
on an access when an observation limits it or a reading shows it used up, and for the session whose runner refused its
order - right after the answer of the outbox push that reported the fact, on the notification worker, one session per
short transaction (`agent_hub.models.outbox`, `agent_hub.models.pending`): such a session keeps its subscription while
that stays eligible and gets a new order only when its access must change; a new order is announced to its device with
the hint `reconcile {}`. The model of a child session is the model its `subagent.request` asked for
(`hub.session.requested_model`, a required model), else the model of the task owner's setting for subagents the hub kept
with it (`hub.session.subagent_setting_model`, a required model too, ADR-1032), else the task's or the owner's. The
budget of the organization's DFX access is still refused by the runner.

**Moves, waits and pauses are decided here** (ADR-818 section 6, step 4). The further occasions of a decision made
again are the hub's own writes and its periodic job (`agent_hub.models.occasions`). A running session keeps the
access it runs on while it may use it (`_staying`: never moved back because an access before it is free again); a
session on an own subscription its provider refused keeps its order while nothing else is allowed (`_holds`). With a
recorded order for a runner that obeys the hub writes what follows from it (`_written`, `agent_hub.models.moves`):
the wait of a main session in `hub.session.wait_until`, `dfx_choice` and `wait_at`, the audit
`session.model_switched` with the notification of the task's owner, and in the order's `cause` what the session ran
on, why it leaves it and until when that is used up (`Reader.former`, `cause.former`) - the fields the runner
renders the continuation sentence from. A decision made again locks the task rows before the lock of the audit
chain (`decide_again`).

**The own subscription is any of several records** (ADR-1882, "Built: the own sessions as a use"): the step
`subscription` asks the owner's marked record (`own_step`) and, on a device that takes them (`Facts.takes_own`), every
other one whose use names the own sessions (`further_own`), judged by the reads and rules of the organization's
subscriptions; `best_own` takes one of them. Its order names it by its ID, in the form of a further subscription, and
every rule of an own access holds for it (`Reader.label`, `Reader.owned`).

**The hold by urgency** (ADR-1148, feature `urgency_quota_pause`; `agent_hub.urgency`). After the walk the rule
`urgency.rule.judge` is asked (`_over`), with the session as it judges it (`_subject`: its task's urgency,
`Facts.urgency`; the source of the walk's order and whether that waits of its own; the hosted orchestrator; the variant
of the figure by the agent program it is pinned to and the model it runs on a subscription; the organization's kept
figure, read once per pass from what the job `urgency.sweep` keeps, `Facts.verified.figures`; and, only in the decision
made for a raise of the task's urgency, the urgency before it, `decide_again(raised_from=...)`). A held order keeps the
walk's access (kind, source, key) and waits until the hub's next look (`urgency.rule.HOLD_NEXT`, kept while it lies
ahead, `recheck`) without the choice of DFX access, with the reason `urgency_hold`: a hold never moves a session to
another access, and the runner carries it out as every wait. A decision whose verdict begins or ends a hold is recorded
(`Judged.changed`), and the hold is written in the transaction that records the order, under the task's row lock and
before the wait of the session (`_held`,
`urgency.store.record`). The look of the periodic review (`changes`) judges the same, without a lock. While the feature
is off nothing is held and every order is the walk's (an open hold ends at the next decision, cause `switch_off`).

**The order between the kinds** (ADR-818 section 2; moved from `agent_runner.model.access.plan`, `_steps` and
`selection.order`, unchanged): `plan(preference)` - `auto` walks the own subscription, the own API key, the
organization's subscriptions (`operator`) and DFX access (`platform`), `subscription` the own subscription and the
organization's subscriptions, `api_key` and `platform` only themselves - and `walk`, which takes the first step with a
free access:

- an own step whose record the owner does not have is skipped; so is the own subscription of an owner whose account
  is already a subscription of one of the owner's organizations (`duplicate`, HOT-39). With an own record the owner
  **belongs to `own`**: a DFX step (`operator`, `platform`) is then taken only with the owner's setting
  `fallback_own_to_dfx` or the task's consent (`Settings.crossing`), and `platform` after used-up subscriptions of the
  organization only with `fallback_operator_to_platform` (`barred`, the one implementation of the crossing rules: the
  model picker `agent_hub.models.choice` calls it as well);
- a session with a required model (the task's model, ADR-641 section 2) takes only steps whose catalog allows it
  (`Reader.serves`) and counts, on the own subscription, the week of its model's family (ADR-641 section 6);
- an own record the session's device cannot open (no `CK`) is not usable now: tried again after `RECHECK` - a
  time of the next try, not a release, so a decision made again before it keeps it (`recheck`) and records nothing;
- an own subscription that is used up without a known end (`quotas.own_release` answers a time that is not after
  now) names no release: it is used up, and a session with nothing else gets a wait until the time of its next try
  (`recheck` after `limits.PROBE`, `Step.probe`) - never until a time that has passed, and never an order without a
  wait (what the runner does with a wait: below, "Nothing free is left");
- an own subscription whose current version its provider refused (`401`/`403`, a block the hub keeps since ADR-818
  section 6) or whose current version needs a login (its owner logged out of it, or its measuring device reported the
  token expired or refused or its renewal refused since that version was stored, `OWN_NEEDS_LOGIN`) is no access for
  every session - a start, a
  child session, a session on another access and a decision made again alike (`own_step`, `walk`; ADR-818 amendment
  of 2026-12-16): the
  incident of 2026-12-16 placed three review children on such a record, and each failed with `401`. It is no access
  until its record changes (a renewal or a login stores a new version) or, for a block that is not confirmed, a
  readable reading of the current version shows the token works again (`limits.read`, `limits._OWN_WORKS`: a confirmed
  block ends only with the next version). Like a missing record it puts the owner into no class
  `own`, so it never bars the free subscriptions of the organization; the paid DFX access keeps its gate - only with
  the setting `fallback_own_to_dfx` or the task's consent (`barred` with `refused`). A running session on it moves at
  its next decision and keeps its order only while nothing is allowed and free (`_holds`). The decision log
  names it as the excluded candidate `own` (`Reader.logged`). This is asked before the device is: a dead record the
  session's device cannot open, or whose order the device's runner refused, bars the organization's subscriptions no
  more than on a device that opens it - with nothing else free the session waits there for the next try, as for every
  own record its device cannot use (`Step.shut`). An own subscription of the other agent program its owner logged out
  of bars the paid DFX access in the same way for a session without a pin, though its walk reads no record of that
  program (`Reader.ended`);
- the hosted orchestrator (ADR-320) walks only the subscriptions of an organization of its owner (`pool_org`,
  `pooled`, the same for both programs): never an own access and never DFX access;
- a session of an admin's private organization (ADR-1907, while the switch `admin_private_accesses` is on) finds
  among the organization's subscriptions also those of every organization its owner is an active admin of in which
  its device acts with an assigned workgroup while its runner (and, for a device of the central relay, every executor
  of it) admits such an order (`admin_served`, `Scope.admin`; the one rule `agent_hub.subscriptions.shared.admin_orgs`
  with the device, `shared.ON_DEVICE`): same
  walk, same ranking, same limits - the decision, its DFX access and its credit stay the session's organization's;
  for a session pinned to the second program's family they are the records of that family those organizations hold or
  persons released for them (`_program_reads`);
- **production logs stay with the permitted provider families** (ADR-775 section 3 as amended on 2026-12-23, moved
  here from the runner's walk with the rest of the order): once the session's task has read production logs
  (`LOGS_READ`, `Facts.logs`), a step whose family and kind are not in the one closed list
  (`combinations.logs_permitted`, `combinations.LOG_PROVIDERS`: the first program's family `claude` and the second
  program's family `openai`, each on its own kinds) - DFX access (`platform`, family `openrouter`) - is left out for
  every decision, whatever the settings allow, and offered as no choice; what is left decides as for a used-up access,
  and with nothing left the session gets no access with `model_quota_exhausted`. A session pinned to the second
  program's family walks its steps after a read exactly as before it; a pinned family outside the
  list is left out, fail closed (`_logs_bar`). The runner still claims a start on DFX access at the hub before it
  makes it (`agent_runner.model.ordered`, `agent_hub.loki.claims`) and refuses the order when the task read the logs
  meanwhile.

**One model and provider family per session** (ADR-791; ADR-818 section 11). A session is bound to one provider
family - `claude` (the owner's subscription and API key, the organization's subscriptions) or `openrouter` (DFX
access) - and to one model for its whole lifetime (`hub.session.bound_family`, `bound_model_id`). The decision
respects the binding (`Facts.family`, `BOUND_FAMILY`): only the steps of the bound family are walked (`plan`,
`Reader.serves`), on the bound model as a required model (`DECIDED_MODEL`), so a session whose family has nothing
free waits for a release there and never crosses to the other family, and a child session nobody chose a model for
takes its parent's binding. The hub sets the binding with its decision (`bind`): the first order with an access for a
runner that carries it out; the device gets it as `sessions[].binding`.

**The task's pinned combination** (ADR-1027, `agent_hub.agents.pinning`). A session of a task pinned to a combination
runs exactly its program, family and access kind, whatever its owner prefers (`Facts.pinned`, `facts_of`): the walk
takes the pinned access kind as the preference and the pinned family as the binding, so it never reaches a step of
another kind or family - `subscription` walks the owner's own subscription and the organization's subscriptions (both of
the kind `subscription`), `api_key` and `platform` only themselves. Where such a walk finds nothing and nothing to wait
for, the session gets no access with `combination_unavailable` and the detail `credential` (`_pinned_order`) instead of
`model_access_unavailable`.

**One walk for both agent programs.** A task pinned to the family of the second agent program (`openai`) goes through
the same walk as one of the first: the own subscription first, the organization's only where the crossing rules allow it
(the owner's setting `fallback_own_to_dfx`, the task's consent), the own and the organization's compared by the one
rule (KONZEPT E-73), all records of the organization - and for an admin's private organization of every organization
it is served for - in one ranking, and a running session kept on its subscription while that stays eligible. The second
program supplies only its records and limit keys (`_program`): the owner's record of `openai_subscription` or
`openai_api_key` under `CK` with the limits of the family's own keys (`own_step`, `limits.own_key` with the family), and
the `openai_subscription` records the organizations hold and those persons released for them, by name or through the
operator's pool (`_program_reads`, ADR-1882; the order `SHARED` with the record's ID, its limits kept under that ID;
released by the one rule `released_owners`). What still differs has its reason where it
stands: no DFX access exists for it (`family_of`), and its models are those of the family's table (`Reader.serves`). An
own subscription whose account an organization of the owner holds is skipped for both (`_walked`). A session that ran on
an organization's record before the crossing rules applied to its program keeps exactly that one while it stays eligible
(`CROSSED_AT`).
The central relay is no condition of it: it serves such a session as it serves the first program's, only while a central
executor serves it online (`agent_hub.central.relay`). A task pinned to the relayed family (`google`) walks no step at
all: its access is the central relay of ADR-538 section 3 (`agent_hub.agents.relay`), never a record a runner could
open. Its owner needs a usable record of the pinned kind, sealed to a central executor (`relay.has_record`), else the
session gets no access with `combination_unavailable` and the detail `credential`; while no relay serves the session
(`relay.deployed`: a central executor serves the relay, the device's runner reaches it, the kind is an API key) it gets
none with the detail `relay`. Otherwise its order is the **relay order** (`_pinned_order`): the pinned kind from the
owner's own record, which only the relay opens and injects - the runner carries it out in the relay form of ADR-538
section 3a and never holds a credential. A session pinned to a family of a further program is bound by its pin, never
to a Claude family (`bind`). While the feature
`multi_agent` is off a task pinned to the first agent program decides as before, and one pinned to another program
gets no access with the detail `feature_off`. The detail stands in the order's `cause` (`cause_of`) and in the
decision log.

Nothing free is left (`order_of`): with a release time among the skipped accesses the session **waits**
(`wait_until` = the earliest release, `dfx_choice` = a DFX access is barred only by the crossing rule, never while the
organization's credit is used up, and - for a first order that binds the session to the family of the access it waits
on - only a DFX access of that family: the bound session could never take one of the other family) - a main session
on the skipped access with the earliest known release (the time of a next try, below, is none: `order_of`), a child
session not at all (`model_quota_exhausted`); without a release time, or when only an own record that does not open
could be waited for, the session gets no access (`model_access_unavailable`). A subscription that serves the session
but is used up, blocked or refused by the runner for a time nobody knows (`HELD`) has a release time for this rule: the
time of its next try after
`limits.PROBE` (`pool`, `own_step`). A running child also waits that long, with the reason `model_access_unavailable`,
for a released subscription that only needs a login, for the owner's own one that is refused, and for a credential it
ran on that was deleted (`_awaits_login`, ADR-4686). What the runner makes of such an order is unchanged: a running
child keeps its gateway and its continuation waits until that time (`agent_runner.model.gateways._without_access`
`KEEP`, `agent_runner.model.retry.align`); a child that has not started yet fails at its start with
`model_quota_exhausted`, like every new child whose order waits (`agent_runner.model.ordered.attempt`); a main
session waits on a used-up one; and a new main session whose only access is blocked or refused by the runner gets an
order without a kind that waits, and fails at its start with `model_access_unavailable` - a running one is
suspended until that time. Every wait is moved by the session's own offset of at most `SPREAD` (`spread`), so the
sessions of one account resume one after the other; the release an order names for the access it leaves stays the
true one. When a wait comes while every subscription of the organization, of any agent program, is used up as a
whole or exhausted or blocked by a limit the hub keeps (`org_outage`, decided from the organization's state alone,
never from one session's model, family or device), its admins are told once per outage that none of them is usable
until the earliest true release, or for an unknown time (`_outage`, `agent_hub.notifications.rules.no_access_rule`);
the periodic job asks the same for every organization with a waiting session, whose order may stay as it is
(`agent_hub.models.occasions.outage`).

**Among the subscriptions the rule of KONZEPT E-73 decides** (ADR-818 sections 3 and 4; `candidates`, `choose`). It is
defined there alone; here `product` gives the free quota, `agent_hub.models.assigned` the sessions that count, `share`
the value compared and `order_key` the order, for every place that chooses a subscription. Candidates are the further
subscriptions the one rule releases for the organization (`agent_hub.subscriptions.shared.released_in`); a token file
of a device is none (ADR-538, amended 2026-12-27): a session whose order still names one (`FILE`) gets a new order by
the same walk (`_former`). Each excluded one keeps its reason: `not_eligible` (the device may not open the owner's
records, or the record does not verify by the hub's verdict, `agent_hub.subscriptions.verdict`, so
"My subscriptions" shows no figure of it), `token` (the measuring device reported the record's token expired or
refused, its renewal refused, or a login that never completed, `LOGIN_CAUSES`, `hub.subscription_need`; or the
session ran on a token file), `blocked` and `deferred` (a central limit), `used_up` (`quotas.subscription_state` with
the family of the session's model, or a central limit, names a release), `not_released` (a subscription the
session ran on that the rule no longer releases), and - for this session only, `limits.marks` - `refuses_model` (the
access refused its model) and `runner_refused` (the runner of its device refused the order, `limits.refuse`), and
`rate_limited` (the access refused a request of this session with a `429` and the provider's wait holds,
`limits.rate_limited`; P1 of 2026-12-22: a deferral keeps every session on a crowded subscription and the answers
of the others end every streak, so the refused session's continuation ran into the same refusal until a person wrote -
it now takes the next candidate, or waits until the mark ends, staggered by `spread`; since 2026-12-31 it is
decided right after the push of the `429` by its row in `hub.access_pending`).
The runner's refusal also bars the owner's own record (`own_step`) and DFX access
(`platform_step`) on that device while it holds; a refusal because the device's catalog does not serve the session's
model bars it for that session alone (`limits.refuses`, `limits.MODEL_NOT_SERVED`). A deferral holds for new
placements only: the session that runs on a deferred subscription keeps it (`KEPT`), and a start whose candidates are
all deferred waits until the first deferral ends (`WAITED`, `deferral`), as on a used-up one. A record on probation
(`limits.probation`: a reading or an answered request ended its block, and no answered request on it was made after
that end) is `deferred` for a session while another live session runs on it by an order made since that end, until
`limits.PROBATION_SPACING` after the newest such order: one session at a time tries it (`_on_probation`). The rest are
ordered by `order_key`; for a Fable model the week is the tighter of the week and a week of Fable (`product`). The
owner's own free subscription competes with the organization's where the crossing rules allow the
organization's for the owner (`_higher_pool`); at an equal value the own one stays, by the walk's order. Only a session
that runs on a subscription keeps it while it
stays eligible (`Scope.keep`, ADR-818 section 6: no running work is interrupted); every start, child session, retry,
end of a wait and move is a new choice. One transaction-scoped advisory
lock (`ACCESS_LOCK`) is held from reading the candidates to the commit that records the placement, and an order on a
subscription or an own API key nothing was compared for is recorded under it as well (`decide`), so a second start
waits for the first and counts it, and so does the choice of the program of a task that starts
(`agent_hub.agents.choice`), which takes the same lock; no network call and no file work happens under it. It is always
taken after the lock of the audit chain (`agent_hub.audit.chain.AUDIT_LOCK`), which the transactions that append audit
rows hold, so the order of the two never differs between two transactions; the placement of a waiting session takes it
after the placement lock and never the audit lock (`agent_hub.scheduler.occupancy`, "Lock order", ADR-2964).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.agents import combinations, pinning, programs, relay
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.billing import credit
from agent_hub.central import relay as central_relay
from agent_hub.config import ModelCatalog
from agent_hub.credentials.eligibility import eligible_owners_sent, is_eligible
from agent_hub.credentials.records import LOGGED_IN, with_login
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept as kept_reads
from agent_hub.db.arrays import uuid_array
from agent_hub.device.features import MODEL_ACCESS_ORDER, PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, OFF, OPEN_PULL_GUARD
from agent_hub.log.platform import PlatformState
from agent_hub.models import assigned, candidate_rows, dfx, limits, moves, quotas
from agent_hub.models.families import FAMILIES
from agent_hub.notifications import rules
from agent_hub.notifications.rules import Notification
from agent_hub.orgs.logs import platform_state
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.profiles.store import effective
from agent_hub.scheduler import settings as bound
from agent_hub.sessions import child_wait
from agent_hub.sessions import rows as session_rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task, refresh_task
from agent_hub.sessions.taskstate import lock_tasks as lock_rows
from agent_hub.subscription_kinds import BY_FAMILY, SUBSCRIPTION_KINDS
from agent_hub.subscriptions import opening, summary
from agent_hub.subscriptions import shared as shared_rule
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.sessions import served_one
from agent_hub.subscriptions.shared import Release, Shared, released_in, walk_kinds
from agent_hub.subscriptions.store import family_reading, reading_of, readings_of
from agent_hub.urgency import rule as urgency
from agent_hub.urgency import store as urgency_store
from agent_hub.usage.binding import online_window

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")
"""The logger of the placement log (`agent_hub.cli.PLACEMENT_LOGGER`): `access.chosen` stands next to
`scheduler.placed`."""

KINDS = ("subscription", "api_key", "platform")
"""The access kinds of the contracts, in the order `auto` tries them."""
PREFERENCES = ("auto", *KINDS)
OPERATOR = "operator"
"""The step of the organization's subscriptions in the walk (its access kind is `subscription`)."""
OWN_STEPS = ("subscription", "api_key")
DFX_STEPS = frozenset({OPERATOR, "platform"})
KIND_OF = {"subscription": "subscription", "api_key": "api_key", OPERATOR: "subscription", "platform": "platform"}
"""The access kind of each step (the catalog's, and the order's `kind`)."""
GATEWAY = {"subscription": "anthropic", "api_key": "anthropic", "platform": "openrouter"}
"""The upstream the gateway of a session reaches by its access kind. A runner provisions another access of the same
upstream into a running gateway in place - the model stays -, and can only suspend and resume a session for an access
of another upstream. A child session is never suspended for its access, so a running one is never ordered onto
another upstream (`Reader.gateway`)."""
CREDENTIAL = {"subscription": "claude_subscription", "api_key": "anthropic_api_key"}
"""The credential kind of the owner's own record of each own step."""

OWN, SHARED, FILE = "own", "shared", "file"
MISSING, UNUSABLE, FREE, USED_UP = "missing", "unusable", "free", "used_up"
REFUSED = "refused"
"""The state of an own subscription whose current version its provider refused (`limits.BLOCKED`) or whose current
version needs a login (`NEEDS_LOGIN`): no access for any session until its record changes (`walk`, module
docstring)."""
OWN_CANDIDATE = "own"
"""The key and source of the owner's own subscription in the decision log (`Reader.logged`): excluded while it is
refused or needs a login, or eligible when it competed with the organization's subscriptions and lost."""
NOT_ELIGIBLE, NOT_RELEASED, TOKEN, BLOCKED, DEFERRED = "not_eligible", "not_released", "token", "blocked", "deferred"
REFUSES_MODEL, RUNNER_REFUSED = "refuses_model", "runner_refused"
RATE_LIMITED = "rate_limited"
"""The same word as `limits.RATE_LIMITED`. Excluded for this session only: it got a `429` on the subscription
and the provider's wait holds (`limits.rate_limited`). The session leaves it for the next eligible candidate (`choose`),
or waits until the mark ends."""
REASONS = (
    USED_UP,
    BLOCKED,
    DEFERRED,
    REFUSES_MODEL,
    TOKEN,
    NOT_RELEASED,
    NOT_ELIGIBLE,
    RUNNER_REFUSED,
    RATE_LIMITED,
)
"""Why a candidate is excluded (ADR-818 section 3)."""
STEP_WHY = {FREE: moves.RELEASED, USED_UP: moves.EXHAUSTED, MISSING: moves.REMOVED}
REASON_WHY = {USED_UP: moves.EXHAUSTED, REFUSES_MODEL: moves.MODEL}
"""Why a session leaves the access of a step by its state, and a subscription of the organization by the reason it is
excluded for (`agent_hub.models.moves.WHY`); anything else is `unusable`."""
WAITED = frozenset({USED_UP, REFUSES_MODEL, DEFERRED, RATE_LIMITED})
"""The reasons with a release time a session without any other access waits for: a used-up subscription, one that
refuses the session's model until the refusal's time has passed, one that is deferred for new placements until
its deferral ends, and one that refused the session itself with a `429` until that mark ends (the wait is staggered by
the session's own offset, `spread`)."""
HELD = (USED_UP, BLOCKED, RUNNER_REFUSED)
"""The reasons of a subscription that exists and serves the session but cannot be used for a time nobody knows: used
up without a known release, blocked by its provider until a new token or reading, refused by the runner of the device
- in this order of preference. A session with nothing else gets a wait until the next try (`pool`, `limits.PROBE`)
instead of an order without a wait: a main session on the used-up one (it can start there and wait), else an order
without a kind that waits - a new main session fails at its start with it (`model_access_unavailable`), a running one
is suspended until that time. A running child keeps its gateway and waits on any of them; a child that has not
started fails at its start with `model_quota_exhausted`, as on every wait (module docstring)."""
KEPT = (None, DEFERRED)
"""The reasons with which a session keeps the subscription it runs on (`Scope.keep`): none, and a deferral - that
holds for new placements only and moves nobody (ADR-818 sections 3 and 6)."""
UNAVAILABLE = "model_access_unavailable"
QUOTA = "model_quota_exhausted"
SUBAGENT_SETTING = "subagent_setting"
"""`source` of `child_model` of a registration answer: the model is the one of the task owner's setting for subagents
(`model_of`, ADR-1032)."""
START, CHILD = "start", "child"
OBSERVATION, READING, REFUSAL, RUNNER = "observation", "reading", "refusal", "runner"
"""The triggers of a decision: the placement of a main session and the creation of a child session, and - for a
session that has an order - an observation of its runner, a new reading of the access it runs on, a refusal of its
order by the runner's own check, and a runner that announces for the first time that it obeys the orders."""
SETTING, CONSENT, MODEL, STORED, RELEASE, TIMER = "setting", "consent", "model", "credential", "release", "timer"
"""The further occasions of ADR-818 section 6 (`agent_hub.models.occasions`): the owner's access settings, the task's
consent, the task's model, an own credential record that changed, a further subscription whose record - and with it
its release - changed, and the periodic job (a release time that passed without any event)."""
RECONCILE_HINT = "reconcile"
"""The hint that announces a new order to the session's device (ADR-818 section 5)."""

FIVE_HOUR, SEVEN_DAY = "five_hour", "seven_day"
"""The two windows whose shares left make the selection figure (`product`)."""
RECHECK = timedelta(seconds=300)
"""An own record the device cannot open is tried again after this time (the runner's `limits.RECHECK_S`)."""
SPREAD = timedelta(seconds=120)
"""The longest offset of a session's wait past the release it waits for (`spread`, 2026-12-14: the sessions on one
used-up subscription all resumed at its release and ran into its limit again together). Two minutes spread a whole
task's subagents over many request rounds and are small against the windows of a subscription (five hours, a week)
and the time of the next try of an access whose release nobody knows (`limits.PROBE`, 15 minutes)."""
ACCESS_LOCK = 742180111
"""The advisory lock around reading the candidates, choosing and recording the placement (ADR-818 section 4)."""


# --- the order between the kinds ---


@dataclass(frozen=True)
class Settings:
    """The owner's crossing rules and the task's consent to DFX access (ADR-081 sections 1 and 5)."""

    own_to_dfx: bool = False
    operator_to_platform: bool = True
    consent: bool = False

    @property
    def crossing(self) -> bool:
        """A step from the owner's own access to a DFX access is allowed (the setting or the task's consent)."""
        return self.own_to_dfx or self.consent


def family_of(step: str, bound: str | None) -> str:
    """The provider family of the access of `step` for a session bound to `bound`: a subscription and an API key are of
    the program's own family - `bound` when it is one of the registry (`agent_hub.subscription_kinds`), whose records
    its steps then read (`record_kind`), else the first program's (`FAMILIES`); a relayed family is none of the registry
    and has no step of the walk (`_fixed`) -; DFX access is always its own."""
    kind = KIND_OF[step]
    return bound if bound is not None and bound in BY_FAMILY and kind != "platform" else FAMILIES[kind]


def record_kind(step: str, family: str | None) -> str:
    """The credential kind of a record of an own step (`subscription`, `api_key`) of the provider family `family` (None:
    the first program's, `FAMILIES`), by the registry of the subscription kinds."""
    entry = BY_FAMILY[FAMILIES[step] if family is None else family]
    return entry.kind if step == "subscription" else entry.api_key_kind


def plan(preference: str, family: str | None = None) -> tuple[str, ...]:
    """The steps an access preference walks, in their order (module docstring); none for an unknown preference.
    `family`: the provider family the session is bound to (ADR-791, ADR-818 section 11) - only the steps of that
    family are walked, those of the preference, else (the preference names only the other family: it changed after
    the session was bound) every step of the family in the order of `auto`. The steps of the other family are never
    walked: they neither serve the session nor put its owner into the cost class `own` for it."""
    if preference not in PREFERENCES:
        return ()
    steps = list(KINDS if preference == "auto" else (preference,))
    if "subscription" in steps:
        steps.insert(steps.index("platform") if "platform" in steps else len(steps), OPERATOR)
    if family is None:
        return tuple(steps)
    kept = tuple(step for step in steps if family_of(step, family) == family)
    return kept or plan("auto", family)


def barred(settings: Settings, *, own: bool, pool_used_up: bool, refused: bool = False) -> frozenset[str]:
    """The DFX steps the crossing rules bar (module docstring): both for an owner who belongs to `own` without
    `Settings.crossing`; for an owner whose own subscription is refused or needs a login (`refused`, the owner's
    order of 2026-12-16: "nimm die abos die frei sind") only the paid DFX access `platform` without
    `Settings.crossing` - the organization's free subscriptions serve, and no paid access is newly allowed;
    `platform` after used-up subscriptions of the organization without `operator_to_platform`."""
    if own and not settings.crossing:
        return DFX_STEPS
    if (refused and not settings.crossing) or (pool_used_up and not settings.operator_to_platform):
        return frozenset({"platform"})
    return frozenset()


@dataclass(frozen=True)
class Step:
    """What the hub knows of the access of one step: `missing` (none), `unusable` (an own record the device cannot
    open, tried again at `until`), `refused` (an own subscription its provider refused or that needs a login: no
    access and no release time for any session until its record changes; `until` is the release it would have
    besides, None for none, and `why` says which), `free`, or `used_up` until `until`. `source` and `key` name the
    access an order for it carries (none for an own access and DFX access), `offered` a DFX access that would serve
    now."""

    state: str
    source: str | None = None
    key: str | None = None
    until: datetime | None = None
    offered: bool = False
    lasting: bool = False
    """A `refused` own subscription is, besides the refusal, used up for a time nobody knows (`until` the time of its
    next try, `probe`)."""
    probe: bool = False
    """A `used_up` (or `refused` and `lasting`) access whose release nobody knows: `until` is the time of the next try
    (`recheck`), no release - nothing names it as the time the access is free again (`Reader.former`)."""
    why: str | None = None
    """Why a `refused` own subscription is no access, as the decision log names it (`Reader.logged`): `blocked` (its
    provider refused its current version, `limits.BLOCKED`) or `token` (its current version needs a login,
    `NEEDS_LOGIN`); and why a `used_up` own subscription is: `refuses_model` (`REFUSES_MODEL`) when only its refusal
    of the session's model uses it up (`own_step`), so the session's wait names the reason `model` as a subscription of
    the organization's does (`Reader.former`); None for every other state."""
    shut: datetime | None = None
    """A `refused` own subscription the session's device could not use besides - it cannot open the record, or its
    runner refused it - is tried again there at this time: with nothing else free the session waits for it (`walk`) and
    does not keep an order the device cannot carry out (`_holds`). None for every other access."""
    again: datetime | None = None
    """Beside a `used_up` subscription of the organization with the known release `until` another one is used up for a
    time nobody knows: the session looks again at this time, the next try of that one (`pool`, `recheck`), and still
    waits on the one with the release. The same between the owner's own subscriptions (`best_own`). None for every other
    access."""
    rank: float | None = None
    """What the choice compares of a free subscription (`share`), None without a measured figure: the walk
    compares the owner's own subscription with the organization's by it (`walk`)."""
    measured_at: datetime | None = None
    """The time of the reading behind `rank` (the decision log, `Reader.logged`)."""
    free: float | None = None
    """The selection figure behind `rank` (`product`, in percent, unrounded; `own_step`)."""
    placements: int = 0
    """The other sessions `rank` counts (`Reader._weighed`)."""


@dataclass
class Outcome:
    """What the walk found: a free access, or the skipped accesses with their release time (and the access a waiting
    session starts on; none for a record that does not open), and whether a DFX access is barred only by the crossing
    rule - `offers` names each such step that would serve now (`order_of` with `binds`)."""

    found: tuple[str, Step] | None = None
    releases: list[tuple[datetime, str, Step | None]] = field(default_factory=list)
    choice: bool = False
    offers: list[str] = field(default_factory=list)
    logs: bool = False
    """A step outside the permitted provider families was left out because the session's task has read production
    logs (`walk`, `logs`; `combinations.logs_permitted`)."""


Look = Callable[[str], Step]
Serves = Callable[[str], bool]


def _take(out: Outcome, step: str, found: Step) -> bool:
    """Put the access of one step into the outcome; True when it is used up."""
    if found.state == FREE:
        out.found = (step, found)
    elif found.until is not None:
        out.releases.append((found.until, step, found if found.state == USED_UP else None))
        out.releases += [] if found.again is None else [(found.again, step, None)]
    return found.state == USED_UP


def _never(_step: str) -> bool:
    """`walk` without a look at the records of the other agent program."""
    return False


def walk(
    preference: str,
    settings: Settings,
    serves: Serves,
    look: Look,
    *,
    duplicate: bool = False,
    family: str | None = None,
    logs: bool = False,
    ended: Callable[[str], bool] = _never,
) -> Outcome:
    """The steps of the preference in order until one has a free access (module docstring). `serves(step)`: the
    step's catalog allows the session's model; `look(step)`: its access; `duplicate`: the owner's own subscription
    is already a subscription of one of the owner's organizations; `family`: the provider family the session is
    bound to - only its steps are walked (`plan`), so a session whose family has nothing free waits for a release
    there and never crosses to the other family; `logs`: the session's task has read production logs - a step whose
    family and kind are outside the permitted provider families (`combinations.logs_permitted`) is left out whatever
    the settings allow, and offered as no choice (ADR-775 section 3 as amended on 2026-12-23, `Outcome.logs`). An own
    subscription its provider refused or that needs a login (`refused`) is no access and names no release - only the
    time of the next try on a device that cannot use it (`Step.shut`) -, for every session (module docstring), and -
    like a missing record - puts the owner into no class `own`: it never bars a free subscription of the
    organization. The paid DFX access (`platform`) stays barred for such an owner without the setting
    `fallback_own_to_dfx` or the task's consent (`barred` with `refused`): the owner's order of 2026-12-16 opened the
    free subscriptions, no paid access. `ended(step)`: an access whose record no step here reads bars the step in the
    same way (`Reader.ended`); asked only for a step no own access bars already."""
    out = Outcome()
    own = pool_used_up = refused = False
    for step in plan(preference, family):
        if logs and not combinations.logs_permitted(family_of(step, family), KIND_OF[step]):
            # marked only for a step that would serve the session: one no access serves gets no access, never "used up"
            out.logs = out.logs or serves(step)
            continue
        if step in OWN_STEPS:
            if step == "subscription" and duplicate:
                continue  # it serves from the organization's subscriptions (HOT-39)
            found = look(step)
            if found.state in (MISSING, REFUSED):
                # a refused or login-required own subscription is no own access the owner has: it never bars the
                # free subscriptions of the organization (the owner's order of 2026-12-16, "nimm die abos die frei
                # sind"); the paid DFX access keeps its consent gate (`barred` with `refused`)
                refused = refused or found.state == REFUSED
                # one the device cannot use besides is tried again there, as every record it cannot use (`Step.shut`)
                out.releases += [] if found.shut is None else [(found.shut, step, None)]
                continue
            own = True  # the owner belongs to `own` even when the required model needs another access
            if serves(step):
                _take(out, step, found)
                if step == "subscription" and out.found is not None:
                    # every subscription the session may use competes by its figure, the own one included
                    better = _higher_pool(preference, settings, serves, look, found, family=family)
                    out.found = out.found if better is None else (OPERATOR, better)
        elif not serves(step):
            continue
        elif step in barred(
            settings, own=own, pool_used_up=pool_used_up, refused=(refused := refused or (not own and ended(step)))
        ):
            # barred by the owner's own access, also a refused one: the session may be offered the choice of a DFX
            # access - the consent the paid access needs
            if (own or refused) and not settings.crossing and look(step).offered:
                out.choice = True
                out.offers.append(step)
            continue
        else:
            used_up = _take(out, step, look(step))
            pool_used_up = pool_used_up or (step == OPERATOR and used_up)
        if out.found is not None:
            break
    return out


def outranks(rank: float | None, than: float | None) -> bool:
    """A share beats another (`share`): a measured one beats one without a figure, a higher one a lower one; an equal
    one does not - the tie goes by the order of the choice (`order_key`, the walk's order)."""
    return rank is not None and (than is None or rank > than)


def share(free: float | None, placements: int) -> float | None:
    """The value KONZEPT E-73 compares, of a subscription with the free quota `free` (`product`) and the sessions
    `placements` that count for it (`agent_hub.models.assigned`); None without a figure. The one implementation of what
    the choice ranks by."""
    return None if free is None else free / (1 + placements)


def _competes(preference: str, settings: Settings, serves: Serves, *, family: str | None) -> bool:
    """The organization's subscriptions compete with the owner's own free one: the preference walks them, their catalog
    serves the session and the crossing rules allow them for an owner of the class `own` (`barred`)."""
    if OPERATOR not in plan(preference, family) or not serves(OPERATOR):
        return False
    return OPERATOR not in barred(settings, own=True, pool_used_up=False)


def _higher_pool(
    preference: str, settings: Settings, serves: Serves, look: Look, own: Step, *, family: str | None
) -> Step | None:
    """The organization's subscription the session takes instead of its owner's own free one (ADR-818 amendments of
    2026-12-16 and 2026-12-31): the free subscription the pool chose, when the pool competes (`_competes`: among
    others the setting `fallback_own_to_dfx` or the task's consent) and its share beats the own one (`outranks`); None
    otherwise - the own subscription stays."""
    if not _competes(preference, settings, serves, family=family):
        return None
    found = look(OPERATOR)
    return found if found.state == FREE and outranks(found.rank, own.rank) else None


def pooled(serves: Serves, look: Look) -> Outcome:
    """The whole walk of the hosted orchestrator: the subscriptions of an organization of its owner, never the
    owner's own access and never DFX access (ADR-320); without an access when their catalog does not allow a required
    model."""
    out = Outcome()
    if serves(OPERATOR):
        _take(out, OPERATOR, look(OPERATOR))
    return out


@dataclass(frozen=True)
class Order:
    """The access a session runs on (ADR-818 section 5): `kind` with `source` (`own`, `shared`, `file`; none for DFX
    access) and `key` (the record ID of a further subscription; in orders before 2026-12-27 also `operator:<label>` of
    a token file), with `wait_until` and `dfx_choice` when it waits on a used-up access; without a kind the session gets
    no access, for `reason`."""

    kind: str | None = None
    source: str | None = None
    key: str | None = None
    wait_until: datetime | None = None
    dfx_choice: bool = False
    reason: str | None = None
    detail: str | None = None
    """Why the task's pinned combination cannot run (`combinations.DETAILS`) with the reason
    `combination_unavailable`; None otherwise."""

    def wait(self) -> dict[str, Any] | None:
        """`wait` of the order: `{until, dfx_choice}`, None when the session does not wait."""
        if self.wait_until is None:
            return None
        return {"until": format_time(self.wait_until), "dfx_choice": self.dfx_choice}


def offset(session: UUID | str) -> timedelta:
    """The session's own offset past the release it waits for: 0 to `SPREAD`, derived from its ID alone, so every
    decision for the session gives the same one and the order stays as it is (`spread`)."""
    digest = hashlib.sha256(str(session).encode("ascii")).digest()
    return timedelta(milliseconds=int.from_bytes(digest[:8], "big") % (SPREAD // timedelta(milliseconds=1) + 1))


def _spreading(facts: Facts) -> datetime | None:
    """The time the session's current order waits until while the time it waits for (`Facts.waiting`, without the
    offset) has passed and its own offset has not, else None: a decision made now keeps the waiting order, whatever it
    finds (an access free, or none), so the sessions of one release are freed one after the other at their own times
    (`spread`; the periodic job looks at every session on a subscription of the organization in each pass,
    `agent_hub.models.occasions`) - not all in the first pass after the release."""
    if facts.waiting is None:
        return None
    until = facts.waiting + offset(facts.session)
    return until if facts.waiting <= facts.now < until else None


def spread(session: UUID | str, order: Order) -> Order:
    """The order with its wait moved by the session's `offset`: the sessions of one account that wait for the same
    release resume within `SPREAD` after it, not at one moment, so they do not run into the provider's limit again
    together. Only the time the session waits until moves; the release an order names for the access it leaves
    (`cause.former`) and the candidates of the log keep the true release. An order without a wait stays as it is."""
    if order.wait_until is None:
        return order
    return replace(order, wait_until=order.wait_until + offset(session))


def _source(step: str, found: Step) -> str | None:
    """`source` of the order for the access `found` of a step: `own` for the owner's marked record and API key, which
    the order does not name, else that of the record it names - also for a record of the own sessions, whose order has
    the form every runner carries out for a further subscription."""
    return OWN if step in OWN_STEPS and found.key is None else found.source


def order_of(out: Outcome, *, depth: int, credit_exhausted: bool, binds: bool = False) -> Order:
    """The order a walk's outcome means for a session of `depth` (module docstring). `binds`: an order with an
    access binds the session to the provider family of that access (`bind`: the first order a runner carries out) -
    then a wait on that access offers the choice of a DFX access only for a barred DFX step of the same family
    (`Outcome.offers`): the bound session never crosses to the other family, so the choice of a DFX access of the
    other family could never be honoured (ADR-791 section 4, ADR-818 section 11)."""
    if out.found is not None:
        step, found = out.found
        return Order(KIND_OF[step], _source(step, found), found.key)
    if not out.releases:
        # only an access outside the permitted provider families would serve, which the task's production logs bar:
        # no access is used up
        # for good, so the session ends as on a used-up access (ADR-775 section 3)
        return Order(reason=QUOTA if out.logs else UNAVAILABLE)
    until = min(when for when, _step, _found in out.releases)
    choice = out.choice and not credit_exhausted
    if depth > 0:
        return Order(wait_until=until, dfx_choice=choice, reason=QUOTA)
    # the skipped access with the earliest known release a session can start on, the first of the walk on a tie; one
    # used up for an unknown time only without a known release: the time of its next try is none (`Step.probe`), as
    # within the organization's subscriptions (`pool`). The wait ends at the earliest time of all, so the session looks
    # again at that next try
    startable = [
        (found.probe, when, index) for index, (when, _step, found) in enumerate(out.releases) if found is not None
    ]
    if not startable:
        return Order(wait_until=until, dfx_choice=choice, reason=UNAVAILABLE)
    _when, step, held = out.releases[min(startable)[2]]
    assert held is not None  # only a startable release was taken
    kind = KIND_OF[step]
    if binds:
        choice = choice and any(FAMILIES[KIND_OF[offer]] == FAMILIES[kind] for offer in out.offers)
    return Order(kind, _source(step, held), held.key, until, choice)


# --- within the organization's subscriptions ---


@dataclass(frozen=True)
class Scope:
    """Whose candidates are asked: the session, the organization whose subscriptions serve it, its device, the
    verified platform state (a platform device's only), the family of its model and the hub time; `model` the model
    it runs on a subscription (None: the subscription's default) and `keep` the subscription it runs on, which it
    keeps while that stays eligible (None: a new choice); `waits`: the session waits on `keep` - it does not run on
    it, so a deferral of it holds for the session as for a new placement."""

    session: UUID
    org: UUID
    device: UUID
    platform: PlatformState | None
    family: str | None
    now: datetime
    model: str | None = None
    keep: str | None = None
    waits: bool = False
    waiting: datetime | None = None
    """Until when the session's current order waits (`Facts.waiting`): a time of the next try keeps to it
    (`recheck`)."""
    shared: dict[Any, Any] | None = field(default=None, repr=False, compare=False)
    """The reads of the organizations' subscriptions the pass of `decide_again` keeps (`Pass.shared`), None outside
    one."""
    piece: Piece | None = field(default=None, repr=False, compare=False)
    """The rows of the session a look of a pass read in a set (`Pass.piece`, `_piece`), None for every decision."""
    admin: tuple[UUID, ...] = ()
    """The organizations an admin's private organization is served for besides `org` (ADR-1907,
    `agent_hub.subscriptions.shared.admin_orgs`; empty for every other session): their releases and their operator's
    pool are candidates as well, with the same limits."""
    program: str | None = None
    """The provider family of the second agent program whose records are the candidates (`_program_reads`), None for the
    first program's."""
    takes_further: bool = False
    """The device opens the further records of `program` (`Facts.takes_further`); without it only the one every runner
    of the program opens is a candidate."""
    takes_lent: bool = False
    """The device opens the records of `program` persons released (`Facts.takes_lent`); without it none of those is a
    candidate."""
    store: bool = True
    """The read of the prepared candidate list writes the rows it judged again (`candidate_rows.read`)."""
    own: UUID | None = None
    """The session's owner while the candidates are that person's records of the own sessions (`_own_reads`), None while
    they are the organization's subscriptions."""
    owned: frozenset[str] = frozenset()
    """The keys of the owner's records of the own sessions: the step `subscription` judges them, so the current order on
    one of them is no subscription the organization stopped releasing (`_former`)."""
    unpaid: bool = False
    """The walk has no paid access after these candidates (`Reader._read`): one its owner logged out of needs a login
    then (`_ended`), so the session fails and a login of either program continues it. Any other walk is offered it as
    before, because without it the walk would go on to paid access."""

    def orgs(self) -> list[str]:
        """`org` and `admin`: whose subscriptions are the candidates (`_org_reads`)."""
        return [str(self.org), *(str(org) for org in self.admin)]


@dataclass(frozen=True)
class Asked:
    """What a decision asks the database about the records of the organization's prepared list, sent as soon as their
    IDs are known (`candidate_rows.read` with `ahead`) and read when it is needed: within a pipeline
    (`agent_hub.operations.register`) the database answers while the hub checks the MACs of the list, and the decision
    waits once instead of once per statement (ADR-1191). Each answer is read once and remembered (`_remembered`). They
    are used only while the whole list held (`candidate_rows.Prepared.stands`)."""

    session: UUID
    device: UUID
    keys: list[str]
    """The access keys of the records, in the order of the list."""
    active: Callable[[], dict[str, list[limits.Limit]]]
    """`limits.active` of the keys."""
    eligible: Callable[[], set[UUID]]
    """`released_owners` of the owners of the records for `device`."""
    refused: Callable[[], dict[str, limits.Turned]]
    """`limits.rate_limited` of the keys for `session`."""
    unproven: Callable[[], dict[str, datetime]]
    """`limits.probation` of the keys."""


@dataclass(frozen=True)
class OrgReads:
    """The organization's further subscriptions as `_shared` reads them before it judges them for one session: the
    releases, the hub's verdict of each record (in the same order), every limit that holds for them (`limits.active`:
    the state each has for everybody, and the marks `candidates` reads for one session), those whose token needs a
    login, and their newest readings by record. Nothing of it depends on the session; the first program's releases and
    verdicts come from the organization's prepared candidate list (`agent_hub.models.candidate_rows`, ADR-1963), the
    second program's from the records themselves (`_program_reads`)."""

    releases: list[Any]
    keys: list[str]
    """The access keys of `releases`, in the same order: a record's ID as text, made once."""
    verdicts: list[str]
    active: dict[str, list[limits.Limit]]
    stale: set[Any]
    readings: Mapping[UUID, dict[str, Any]]
    asked: Asked | None = None
    """What was asked for exactly these records besides (`Asked`), for the session and device the reads were made for;
    None when a part of the prepared list did not hold."""


@dataclass(frozen=True)
class Draft:
    """A candidate before the placements on it are counted: its row of "My subscriptions" (`row`, made when asked:
    only the log of an excluded candidate shows it, `_figure`; None for one that is gone), the reason it is excluded
    and the release of a used-up one."""

    key: str
    source: str
    row: Callable[[], summary.Row | None]
    reason: str | None
    until: datetime | None = None
    windows: Sequence[dict[str, Any]] | None = None
    """The windows of its newest readable reading (`product`), None without one."""
    read_at: datetime | None = None
    """The time of that reading."""


@dataclass(frozen=True)
class Candidate:
    """One subscription a session of the organization could run on (module docstring): `reason` None for an eligible
    one, `free` its free quota (`product`, unrounded) measured at `measured_at` (None: no figure),
    `placements` the other sessions that count for it (`agent_hub.models.assigned`), `until` the release of a used-up
    one."""

    key: str
    source: str
    reason: str | None
    free: float | None = None
    measured_at: datetime | None = None
    placements: int = 0
    until: datetime | None = None

    @property
    def rank(self) -> float | None:
        """What the choice compares (`share`); None without a figure."""
        return share(self.free, self.placements)

    def as_json(self) -> dict[str, Any]:
        """The candidate as the decision log keeps it."""
        return {
            "key": self.key,
            "source": self.source,
            "eligible": self.reason is None,
            "reason": self.reason,
            "free": self.free,
            "measured_at": None if self.measured_at is None else format_time(self.measured_at),
            "placements": self.placements,
            "rank": self.rank,
            "until": None if self.until is None else format_time(self.until),
        }


def order_key(rank: float | None, placements: int, key: str) -> tuple[int, float, float, str]:
    """The place of a candidate in the order of the choice (KONZEPT E-73) by its rank (`Candidate.rank`), its counted
    sessions and its key; what the rule leaves open - an equal value, or none - goes to the fewest sessions, then to the
    smaller key. The one implementation of that order: the choice
    (`_order`) and the explanation of a logged decision (`agent_hub.models.explain`) call it, so the explanation never
    orders the candidates differently from the choice."""
    return (1, 0.0, float(placements), key) if rank is None else (0, -rank, float(placements), key)


DECIDED = "decided"
"""The field of the chosen candidate in the decision log that says what put it first (`decided_by`)."""
BY_FREE = "free"
BY_SESSIONS = "sessions"


def decided_by(found: Sequence[Candidate], key: str | None, source: str | None, waits: bool) -> str | None:
    """What put the subscription `key` of an order first in the order of the choice, said once, when the decision is
    made, and kept with it (`log_of`; KONZEPT E-101: the request for a session reads it and derives nothing):
    `BY_SESSIONS` when another eligible candidate had no less free quota and more counted sessions, else `BY_FREE`.
    None when the session does not run on a chosen subscription of the organization - the order names none or waits
    (`waits`), the chosen one is excluded or has no figure - and for a session that keeps its subscription while
    another eligible one ranks before it now."""
    if key is None or source not in (SHARED, FILE) or waits:
        return None
    chosen = next((item for item in found if item.key == key), None)
    if chosen is None or chosen.reason is not None or chosen.free is None:
        return None
    others = [item for item in found if item is not chosen and item.reason is None]
    place = order_key(chosen.rank, chosen.placements, chosen.key)
    if any(order_key(item.rank, item.placements, item.key) < place for item in others):
        return None
    free, sessions = chosen.free, chosen.placements
    busier = any(item.free is not None and item.free >= free and item.placements > sessions for item in others)
    return BY_SESSIONS if busier else BY_FREE


def log_of(found: Sequence[Candidate], key: str | None, source: str | None, waits: bool) -> list[dict[str, Any]]:
    """The candidates of a decision as its log keeps them (`Candidate.as_json`), the chosen one with what put it first
    (`DECIDED`, only where `decided_by` names it)."""
    factor = decided_by(found, key, source, waits)
    listed = [candidate.as_json() for candidate in found]
    if factor is not None:
        for item in listed:
            if item["key"] == key:
                item[DECIDED] = factor
                break
    return listed


def _order(candidate: Candidate) -> tuple[int, float, float, str]:
    """The order of the eligible candidates (`order_key`)."""
    return order_key(candidate.rank, candidate.placements, candidate.key)


def choose(candidates: Iterable[Candidate]) -> Candidate | None:
    """The eligible candidate the order of the choice puts first (`order_key`), None without one."""
    return min((candidate for candidate in candidates if candidate.reason is None), key=_order, default=None)


def product(windows: Iterable[dict[str, Any]] | None, now: datetime, *, fable: bool = False) -> float | None:
    """The free quota of a subscription as KONZEPT E-73 counts it (the selection figure), in percent and unrounded. A
    window whose reset has passed is whole again (`summary.free_percent`). For a Fable model
    (`fable`) the week is the tighter of the week and a week of Fable, and a week of Fable alone measures the
    subscription as well - its 5-hour window and week whole, capped by the week of Fable -, as the Fable variant of
    "My subscriptions" counts it (`summary.for_fable`, `summary.window_product`); for any other session a week of
    Fable is no window of the figure. None without a reading and for one that reports none of these windows: such a
    subscription is not measured and stays eligible (`order_key`).

    Why a readable reading may miss one of the two windows (ADR-818 amendment of 2026-12-21): the provider's usage
    document reports a window only while one is open - after a reset, until the subscription is used again, it names no
    5-hour window (or no week) - so a missing window of a readable reading is one nobody used, exactly as "My
    subscriptions" counts it (`summary.window_product`). The incident of 2026-12-21: three subscriptions that "My
    subscriptions" showed 100 % free after their weekly reset had no figure here, got no session and so never opened the
    window again."""
    if windows is None:
        return None
    at = summary.ms_of(now)
    five: list[float] = []
    week: list[float] = []
    for item in windows:
        name, used = str(item["window"]), item.get("used_percent")
        if used is None:
            continue
        left = summary.free_percent(float(used), summary.ms(item.get("resets_at")), at) / 100
        if name == FIVE_HOUR:
            five.append(left)
        elif name == SEVEN_DAY or (fable and quotas.is_fable(name)):
            week.append(left)
    if not five and not week:
        return None
    return min(five, default=1.0) * min(week, default=1.0) * 100


def _figure(row: summary.Row | None, fable: bool, now: datetime) -> tuple[float | None, datetime | None]:
    """The figure "net free" of a row as "My subscriptions" shows it (`fable`: the Fable variant) and the time of the
    reading behind it; none without a figure or a reading. Only the log of an excluded candidate shows it."""
    if row is None:
        return None, None
    shown = summary.for_fable([row], fable)[0]
    figure = summary.account_free(shown, summary.ms_of(now))
    if figure is None or shown.reading is None:
        return None, None
    return figure.free, summary.EPOCH + timedelta(milliseconds=shown.reading.at)


def _read_at(reading: dict[str, Any] | None) -> tuple[Sequence[dict[str, Any]] | None, datetime | None]:
    """The windows of a readable reading and its time (`Draft`), none for a missing or unreadable one."""
    if reading is None or reading.get("unreadable") or reading.get("fetched_at") is None:
        return None, None
    if isinstance(reading["fetched_at"], datetime):  # the own subscription of a further program (`family_reading`)
        return reading["windows"], reading["fetched_at"]
    return reading["windows"], parse_time(reading["fetched_at"])


LOGIN_CAUSES = (
    "n.cause IN ('token_expired', 'token_refused', 'renewal_failed', 'login_incomplete')"
    " AND n.fetched_at >= c.updated_at"
)
"""SQL over a need `n` and its record `c`: the record's current version needs a login (`NEEDS_LOGIN`,
`OWN_NEEDS_LOGIN`)."""
NEEDS_LOGIN = (
    "SELECT n.credential_id::text FROM hub.subscription_need n JOIN hub.credential c ON c.id = n.credential_id"
    " WHERE n.credential_id = ANY(%b) AND " + LOGIN_CAUSES
)
"""The records whose measuring device reported that their token expired or was refused, that their renewal failed or
that their login never completed (`quota.need`, 05-runner.md section 10.6a): the hub's only knowledge of a record's
token - its `expires_at` is sealed in the record. Only a report made since the record's newest version was stored
counts: a new login or a renewal stores a new version, and a report from before it is about the token it replaced. The
causes are the same for both agent programs: `renewal_failed` says that the provider refused the renewal, or that the
usage endpoint still answers `401` for the renewed login - never that a renewal failed for a passing reason, nor a
`403` of that endpoint."""


def needing_login(connection: Connection, records: Sequence[UUID]) -> set[str]:
    """Those of `records` whose current version needs a login (`NEEDS_LOGIN`), by ID; one statement for all, none
    without a record (an empty list names no element type in the binary format)."""
    if not records:
        return set()
    return {row[0] for row in connection.execute(NEEDS_LOGIN, (list(records),)).fetchall()}


def _first(*found: tuple[bool, str]) -> str | None:
    """The first reason that holds."""
    return next((reason for holds, reason in found if holds), None)


def _org_reads(connection: Connection, scope: Scope) -> OrgReads:
    """What `_shared` reads of the organization's further subscriptions, whatever session asks: the releases, verdicts,
    readings and need marks from the organization's prepared candidate list (`candidate_rows.read`, ADR-1963), and the
    limits the hub keeps for them. For an admin's private organization (`Scope.admin`, ADR-1907) they are the union of
    the prepared lists of the organization and of the organizations it is served for (`candidate_rows.admin_read`,
    ADR-1963 section 1a), and the volume bound is held on the set served (ADR-1907 section 7a): above it only the
    private organization's own releases are candidates. For a session of the second agent program they are that
    program's records (`_program_reads`)."""
    if scope.own is not None:
        return _own_reads(connection, scope, scope.own)
    if scope.program is not None:
        return _program_reads(connection, scope, scope.program)
    settings = bound.access()
    key = None if settings is None else settings.verdict_key
    asked: list[Asked] = []
    if scope.admin:
        prepared = candidate_rows.admin_read(
            connection, scope.org, scope.platform, scope.now, key, admin=scope.admin, store=scope.store
        )
    else:
        prepared = candidate_rows.read(
            connection,
            scope.org,
            scope.platform,
            scope.now,
            key,
            store=scope.store,
            ahead=lambda records, owners: asked.append(_ask(connection, scope, records, owners)),
        )
    # only while the whole list held: what was read again since (a release, an owner, a reading) needs newer answers
    sent = asked[0] if asked and prepared.stands else None
    keys = [str(release.id) for release in prepared.releases] if sent is None else sent.keys
    active = limits.active(connection, keys, scope.now) if sent is None else sent.active()
    return OrgReads(prepared.releases, keys, prepared.verdicts, active, prepared.stale, prepared.readings, sent)


def _program_reads(connection: Connection, scope: Scope, family: str) -> OrgReads:
    """`_org_reads` of the second agent program's provider family `family`: the records of its subscription kind that
    the organization and those it is served for (`Scope.admin`) hold - all of them on a device that opens further ones
    (`Scope.takes_further`), else the one every runner of the program opens -, each released to the sessions of its
    organization, and on a device that opens those (`Scope.takes_lent`) the ones persons released for these
    organizations, by the one rule of both programs, the operator's pool included (`shared.lent`). The records of the
    organizations served are read with the volume bound of ADR-1907 section 7a in their own statement, which fails
    closed (`shared.admin_records`, `shared.admin_further`). The limits of the one a runner
    reads without naming it are kept under the family's key of its organization as well (`store.access_keys`), so they
    count with those of its ID. Each record's verdict is the one rule of both programs (`verdict.of_records`), by which
    the first program's candidates are judged as well: by the digest of the stored bytes, with the signature checks
    this process keeps since before it served (`verdict.warm`). The prepared lists hold these records with a verdict as
    well (`Prepared.programs`), for the check of an outage (`org_outage`), but serve the walk the releases of the first
    program alone; the walk asks for the verdict itself, because the union of several lists an admin's private
    organization reads names none of them (ADR-1963, section 1b). Only a record whose use names its organization is
    read (`shared.SERVES_OWNER`)."""
    kind = record_kind("subscription", family)
    primary = org_record(connection, scope.org, kind)
    unnamed = {} if primary is None else {primary: scope.org}
    for org, record in shared_rule.admin_records(connection, scope.org, scope.admin, kind).items():
        unnamed[record] = UUID(org)
    owners = dict(unnamed)
    if scope.takes_further:
        owners |= dict.fromkeys(shared_rule.org_further(connection, scope.org, kind), scope.org)
        for org, records in shared_rule.admin_further(connection, scope.org, scope.admin, kind).items():
            owners |= dict.fromkeys(records, UUID(org))
    releases = [Release(record, org, kind, (str(org),), ()) for record, org in owners.items()]
    if scope.takes_lent:
        lent = shared_rule.lent(connection, scope.orgs(), scope.platform, kind, private=scope.org)
        releases += lent
        owners |= {release.id: release.owner for release in lent}
    keys = [str(release.id) for release in releases]
    by_family = {str(record): limits.own_key(org, family) for record, org in unnamed.items()}
    found = limits.active(connection, [*keys, *by_family.values()], scope.now)
    active = {key: [*found.get(key, []), *found.get(by_family.get(key, ""), [])] for key in keys}
    ids = list(owners)
    judged = verdict_rule.of_records(connection, owners.items(), scope.platform, kinds=(kind,))
    verdicts = [judged[record] for record in ids]
    return OrgReads(releases, keys, verdicts, active, needing_login(connection, ids), readings_of(connection, ids))


def _own_reads(connection: Connection, scope: Scope, owner: UUID) -> OrgReads:
    """`_org_reads` of the records `owner` uses for the own sessions besides the marked one (`shared.own_used`), of
    either agent program: judged by exactly what an organization's subscriptions are judged by - the hub's verdict, the
    limits under the record's ID, its need of a login and its newest reading - and needing a login like the marked one
    once its owner logged out of it. One the hub's verdict does not verify is left out: it is an access nobody has, on
    whatever device."""
    kind = record_kind("subscription", scope.program)
    held = _own_used(connection, owner, kind, scope.shared)
    return _own_judged(connection, held, kind, scope.platform, scope.now)


def _own_judged(
    connection: Connection, held: Sequence[Release], kind: str, platform: PlatformState | None, now: datetime
) -> OrgReads:
    """The reads of `_own_reads` over the records `held` of `kind`; no statement without one."""
    if not held:
        return OrgReads([], [], [], {}, set(), {})
    judged = verdict_rule.of_records(
        connection, [(release.id, release.owner) for release in held], platform, kinds=(kind,)
    )
    releases = [release for release in held if judged[release.id] == summary.VERIFIED]
    ids = [release.id for release in releases]
    keys = [str(record) for record in ids]
    active = limits.active(connection, keys, now)
    verdicts = [summary.VERIFIED] * len(ids)
    # no device reports a logout, so the hub's own knowledge of it counts here, as for the marked one (`own_refusal`)
    stale = needing_login(connection, ids) | without_login(connection, ids)
    return OrgReads(releases, keys, verdicts, active, stale, readings_of(connection, ids))


def without_login(connection: Connection, ids: Sequence[UUID]) -> set[str]:
    """The keys of those of the records `ids` their owner logged out of (`records.with_login`)."""
    held = with_login(connection, ids)
    return {str(record) for record in ids if record not in held}


def own_serving(
    connection: Connection, owner: UUID, kind: str, *, platform: PlatformState | None, now: datetime
) -> list[Release]:
    """The records of `kind` `owner` uses for the own sessions besides the marked one that may serve on some device:
    those the hub's verdict verifies, which their provider did not refuse and which need no login - the ones that are
    an own access for `further_own`, on whatever device (`agent_hub.scheduler.reach`)."""
    reads = _own_judged(connection, _own_used(connection, owner, kind, None), kind, platform, now)
    blocked = {key for key, limit in limits.states_in(reads.active).items() if limit.kind == limits.BLOCKED}
    out = reads.stale | blocked
    return [release for key, release in zip(reads.keys, reads.releases, strict=True) if key not in out]


def own_held(connection: Connection, owner: UUID, kind: str, platform: Callable[[], PlatformState | None]) -> bool:
    """`owner` has such a record the hub's verdict verifies, also one that serves no session now (`own_serving`):
    without the setting to cross it bars the paid DFX access (`barred`). `platform` is read only when there is one."""
    held = _own_used(connection, owner, kind, None)
    if not held:
        return False
    pairs = [(release.id, release.owner) for release in held]
    return summary.VERIFIED in verdict_rule.of_records(connection, pairs, platform(), kinds=(kind,)).values()


def _own_used(connection: Connection, owner: UUID, kind: str, kept: dict[Any, Any] | None) -> list[Release]:
    """`shared.own_used` of one person and kind, read once per pass of `decide_again` (`kept`, `Pass.shared`)."""
    read = partial(shared_rule.own_used, connection, [owner], (kind,))
    return list(read() if kept is None else _kept(kept, ("own_used", owner, kind), read))


def _remembered[T](read: Callable[[], T]) -> Callable[[], T]:
    """`read`, made once: a statement's answer can be fetched only once, and a pass of `decide_again` asks again."""
    found: list[T] = []

    def once() -> T:
        if not found:
            found.append(read())
        return found[0]

    return once


def _ask(connection: Connection, scope: Scope, records: list[UUID], owners: list[UUID]) -> Asked:
    """Send what the decision asks about the records of the prepared list (`Asked`)."""
    keys = [str(record) for record in records]
    return Asked(
        scope.session,
        scope.device,
        keys,
        _remembered(limits.active_sent(connection, keys, scope.now)),
        _remembered(released_owners_sent(connection, scope.device, owners)),
        _remembered(limits.rate_limited_sent(connection, scope.session, keys, scope.now)),
        _remembered(limits.probation_sent(connection, keys, scope.now)),
    )


def _org_key(scope: Scope) -> tuple[Any, ...]:
    """The key `_shared` keeps the organization's reads (`OrgReads`) under in `Scope.shared`."""
    opens = (scope.takes_further, scope.takes_lent)
    return ("org", scope.org, scope.admin, scope.platform is None, scope.now, scope.program, *opens, scope.own)


def _active(connection: Connection, scope: Scope, keys: Sequence[str]) -> dict[str, list[limits.Limit]]:
    """The limits that hold for the candidates `keys` (`limits.active`): those of the organization's further
    subscriptions as `_shared` read them for this decision or pass (`OrgReads.active`), and of the other candidates -
    a subscription that is no longer released - read here (ADR-1191: no second read of the same
    rows)."""
    reads = None if scope.shared is None else scope.shared.get(_org_key(scope))
    if reads is None:
        return limits.active(connection, keys, scope.now)
    read = set(reads.keys)
    return {**reads.active, **limits.active(connection, [key for key in keys if key not in read], scope.now)}


def _no_row() -> summary.Row | None:
    """The row of a candidate that is gone (`Draft.row`)."""
    return None


def _kept_reads(connection: Connection, scope: Scope) -> OrgReads:
    """`_org_reads`, made once per organization in a pass of `decide_again` (`Scope.shared`)."""
    if scope.shared is None:
        return _org_reads(connection, scope)
    key = _org_key(scope)
    found: OrgReads | None = scope.shared.get(key)
    if found is None:
        found = scope.shared[key] = _org_reads(connection, scope)
    return found


def _opened_owners(connection: Connection, scope: Scope, reads: OrgReads) -> set[UUID]:
    """The owners of the records `reads` whose key the session's device holds, by the one release rule of an
    organization's subscriptions (`released_owners`, ADR-1882 amendment of 2026-12-23); without the answer asked ahead
    (`Asked`) only the owners of a verified record are asked for."""
    if reads.asked is not None and reads.asked.device == scope.device:
        return reads.asked.eligible()
    verified = zip(reads.releases, reads.verdicts, strict=True)
    owners = [release.owner for release, verdict in verified if verdict == summary.VERIFIED]
    return released_owners(connection, scope.device, owners)


def _shared(connection: Connection, scope: Scope) -> list[Draft]:
    """The further subscriptions the one rule releases for the organization (ADR-788), each with the limit the hub
    keeps centrally for it (`limits.state`) - the state "My subscriptions" shows of it. The reads that do not depend
    on the session are made once per organization in a pass of `decide_again` (`Scope.shared`, `OrgReads`), and the
    drafts with the owners the device may open once per device and model family; every read covers all subscriptions
    in one statement (ADR-1191 section 4: no statement per subscription and session)."""
    kept = {} if scope.shared is None else scope.shared
    org_key = _org_key(scope)
    reads = _kept_reads(connection, scope)
    releases, verdicts, stale, readings = reads.releases, reads.verdicts, reads.stale, reads.readings
    # the drafts depend on the session only by its device (eligibility) and its model's family (`subscription_state`)
    drafts_key = ("drafts", *org_key, scope.device, scope.family)
    if drafts_key in kept:
        return list(kept[drafts_key])
    eligible = _opened_owners(connection, scope, reads)
    held = limits.states_in(reads.active)
    found = []
    for key, release, verdict in zip(reads.keys, releases, verdicts, strict=True):
        reading = readings.get(release.id)
        windows = [] if reading is None else reading["windows"]
        limit = held.get(key)
        kind, end = (None, None) if limit is None else (limit.kind, limit.until)
        exhausted = kind == limits.EXHAUSTED
        until = quotas.subscription_state(
            windows, scope.now, limited=exhausted, until=end if exhausted else None, family=scope.family
        )
        # the row of "My subscriptions" is made only for the log of a candidate that ends up excluded (`_figure`)
        row = partial(_shared_row, release, verdict, reading, limit, scope.now)
        reason = _first(
            # a record the hub's verdict does not verify is in no figure of "My subscriptions", nor here
            (verdict != summary.VERIFIED or release.owner not in eligible, NOT_ELIGIBLE),
            (key in stale, TOKEN),
            (kind == limits.BLOCKED, BLOCKED),
            (until is not None, USED_UP),
            (kind == limits.DEFERRED, DEFERRED),
        )
        # a deferral ends by its time: a start with nothing else waits for it
        figures, read_at = _read_at(reading)
        found.append(Draft(key, SHARED, row, reason, end if reason == DEFERRED else until, figures, read_at))
    if scope.shared is not None:
        kept[drafts_key] = tuple(found)
    return found


def _shared_row(
    release: Any,
    verdict: str,
    reading: dict[str, Any] | None,
    limit: limits.Limit | None,
    now: datetime,
) -> summary.Row:
    """The row of "My subscriptions" of a released subscription (`Draft.row`)."""
    return summary.shared_row(Shared.of(release), verdict, reading, limit, now)


def recheck(now: datetime, span: timedelta, waiting: datetime | None = None) -> datetime:
    """When an access without an end of its own is tried again: `span` from now - an own record the device cannot
    open (`RECHECK`), a deferral nobody named the end of (`limits.DEFER`). Such a time is no release: read anew it
    would move with every look. So while the session's current order waits until a time that lies ahead and no
    later than that (`waiting`), that time stands: a decision made again inside it gives the same order, and nothing
    new is recorded or announced. Once it has passed, the next try gets its own time."""
    if waiting is not None and now < waiting <= now + span:
        return waiting
    return now + span


def deferral(entry: dict[str, Any], now: datetime, waiting: datetime | None = None) -> datetime:
    """Until when a deferred subscription of the organization is deferred, by its entry as the model picker gets
    it (`agent_hub.models.choice.shared_with`): the end of the limit the hub keeps for it; without one the longest a
    deferral lasts (`recheck`: for a session whose order waits for that already, `waiting`, the time it waits
    until)."""
    return recheck(now, limits.DEFER, waiting) if entry["until"] is None else parse_time(entry["until"])


def _former(connection: Connection, scope: Scope, known: set[str]) -> list[Draft]:
    """The subscription the session's current order names when it is no candidate any more: a further subscription
    the rule no longer releases, or a token file, which is no candidate any more. None among the records of the own
    sessions (`Scope.own`), and none for one of those (`Scope.owned`): it is asked by the step `subscription`."""
    if scope.own is not None:
        return []
    if scope.piece is None:
        row = connection.execute(
            "SELECT source, key FROM hub.session_access WHERE session_id = %s AND key IS NOT NULL", (scope.session,)
        ).fetchone()
    else:
        # the same two columns of the same row, as the piece read them with the order (`CURRENTS`)
        order = scope.piece.orders[scope.session]
        row = None if order is None or order[2] is None else (order[1], order[2])
    if row is None or row[1] in known or row[1] in scope.owned:
        return []
    return [Draft(row[1], row[0], _no_row, NOT_RELEASED if row[0] == SHARED else TOKEN)]


def _on_probation(used: assigned.Used) -> datetime | None:
    """Until when a record on probation (`limits.probation`) is deferred for a further session: one session at a time
    is placed on it, so `limits.PROBATION_SPACING` after the newest placement of another live session that runs on it
    since its probation began (`assigned.Used.tried`: the time its order that does not wait was made); None while it is
    on no probation or nobody was placed on it since."""
    return None if used.tried is None else used.tried + limits.PROBATION_SPACING


def _kept(kept: dict[Any, Any], key: Any, read: Callable[[], Any]) -> Any:
    """The read of `key` that `kept` holds, else `read` once and kept there (`Pass.shared`)."""
    if key not in kept:
        kept[key] = read()
    return kept[key]


def _ended(connection: Connection, scope: Scope, drafts: Sequence[Draft], kept: dict[Any, Any]) -> set[str]:
    """The keys of the subscriptions `drafts` of the organization their owner logged out of (`records.with_login`), for
    a walk without paid access (`Scope.unpaid`), none for any other; one statement for all, once per pass."""
    if not scope.unpaid:
        return set()
    ids = {draft.key: UUID(draft.key) for draft in drafts}
    held = _kept(kept, ("logins", tuple(sorted(ids))), lambda: with_login(connection, ids.values()))
    return {key for key, record in ids.items() if record not in held}


def candidates(connection: Connection, scope: Scope) -> list[Candidate]:
    """Every candidate of a session with its reason, figure, counted placements and release, by key (module
    docstring)."""
    if scope.shared is None:
        # a decision outside a pass keeps its reads for itself, so what it read once serves it to the end
        scope = replace(scope, shared={})
    drafts = _shared(connection, scope)
    ended = _ended(connection, scope, drafts, {} if scope.shared is None else scope.shared)
    drafts = [*drafts, *_former(connection, scope, {draft.key for draft in drafts})]
    # what excludes a candidate for this session only: a model it refused, a refusal of this device's runner
    keys = [draft.key for draft in drafts]
    # one read of the limits that hold serves both marks; in a pass of `decide_again` the limits and the records on
    # probation of the same keys are read once (`Scope.shared`: no decision writes a limit)
    kept = {} if scope.shared is None else scope.shared
    held = _kept(kept, ("active", tuple(sorted(set(keys))), scope.now), lambda: _active(connection, scope, keys))
    marks = limits.marks_in(held, model=scope.model, device=scope.device, session=scope.session)
    refusals = limits.refusals_in(held, model=scope.model)
    # the subscriptions that refused this session itself with a `429` lately: it leaves them (`RATE_LIMITED`)
    limited, unproven = _marked(connection, scope, keys, kept)
    # the sessions are asked before the candidates are judged, so within a pipeline the database counts meanwhile
    # (ADR-1191)
    counted = (
        assigned.sent(connection, scope.session, keys, unproven, scope.now)
        if scope.piece is None
        else scope.piece.placed.sent(connection, scope.session, keys, unproven)
    )
    fable = scope.family == quotas.FABLE
    figures = [product(draft.windows, scope.now, fable=fable) for draft in drafts]
    used = counted()
    judged = []
    for draft, figure in zip(drafts, figures, strict=True):
        # what excludes it for this session only counts before a deferral, which a session on it would keep
        reason = marks.get(draft.key, draft.reason) if draft.reason in KEPT else draft.reason
        turned = limited.get(draft.key)
        if reason in KEPT and turned is not None and turned.holds(draft.windows, draft.read_at, scope.now):
            # never kept: the session itself was refused on it, so its continuation must not run there again
            reason = RATE_LIMITED
        if draft.key in ended and (reason not in KEPT or scope.waits or draft.key != scope.keep):
            # its owner logged out of it; a session that runs on it stays until its provider refuses it
            reason = TOKEN
        # a subscription that refuses the session's model serves it again when the refusal's time has passed; a
        # refusal of the runner names no release here
        until = (
            refusals.get(draft.key)
            if reason == REFUSES_MODEL
            else turned.until
            if reason == RATE_LIMITED and turned is not None
            else draft.until
            if reason == draft.reason
            else None
        )
        tried = _on_probation(used[draft.key])
        if reason is None and tried is not None and tried > scope.now:
            reason, until = DEFERRED, tried
        if reason is None:
            free, measured_at = figure, None if figure is None else draft.read_at
        else:
            # an excluded one is ranked by nothing: the log shows the figure "My subscriptions" shows of it
            free, measured_at = _figure(draft.row(), fable, scope.now)
        judged.append((draft, reason, free, measured_at, until))
    found = [
        Candidate(
            draft.key,
            draft.source,
            reason,
            free,
            measured_at,
            used[draft.key].count,
            until if until is not None and until > scope.now else None,
        )
        for draft, reason, free, measured_at, until in judged
    ]
    return sorted(found, key=lambda candidate: candidate.key)


def _marked(
    connection: Connection, scope: Scope, keys: list[str], kept: dict[Any, Any]
) -> tuple[dict[str, limits.Turned], dict[str, datetime]]:
    """The subscriptions among `keys` that refused the session itself lately (`limits.rate_limited`), and those on
    probation (`limits.probation`, read once per pass for the same keys): as asked with the prepared list (`Asked`),
    and asked here for the other candidates - a subscription that is no longer released -, or for all
    of them without such a list. Both are sent before one is read, so within a pipeline they wait once (ADR-1191)."""
    reads = kept.get(_org_key(scope))
    asked = None if reads is None else reads.asked
    known: set[str] = set() if asked is None else set(asked.keys)
    others = [key for key in keys if key not in known]
    own = asked is not None and asked.session == scope.session
    refused = limits.rate_limited_sent(connection, scope.session, others if own else keys, scope.now)
    unproven = _kept(
        kept,
        ("probation", tuple(sorted(set(keys))), scope.now),
        lambda: limits.probation(connection, others, scope.now) | ({} if asked is None else asked.unproven()),
    )
    return refused() | (asked.refused() if own and asked is not None else {}), unproven


def lock_placements(connection: Connection, shared: dict[Any, Any] | None = None) -> None:
    """The two advisory locks a decision among several subscriptions holds until its commit (`pool`), always in this
    order; the placement of a waiting session takes the second alone (`audit.chain.without_audit_lock`). The choice of
    the program of a task that starts takes them too (`agent_hub.agents.choice`), so it and a placement count what the
    other one assigned. In a pass of
    `decide_again` (`shared`) the transaction holds both after its first decision: taking them again would change
    nothing."""
    if shared is not None and shared.get("locked"):
        return
    wait_audit_lock(connection)
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (ACCESS_LOCK,))
    if shared is not None:
        shared["locked"] = True


def pool(connection: Connection, scope: Scope, *, locked: bool = True) -> tuple[Step, list[Candidate]]:
    """The step of the organization's subscriptions under the advisory lock (module docstring): the subscription the
    session runs on while it stays eligible (`Scope.keep`: a session is moved only when its access must change) -
    also while it is only deferred, because a deferral holds for new placements and moves nobody (`KEPT`; not for a
    session that waits on it, `Scope.waits`) -, else
    the chosen candidate, else the one with the earliest known release - a used-up one, one that refuses the
    session's model until the refusal's time has passed (ADR-081 section 4 point 8: the session keeps its model and
    waits), or a deferred one until its deferral ends (`WAITED`) -, else one that is held for a time nobody knows
    (`HELD`) until the time of its next try, else none; and every candidate for the log. While one waits for a known
    release and another one is used up without one, the session looks again at the next try of that one (`Step.again`),
    as it does between the steps of the walk (`order_of`).

    The lock of the audit chain is taken first: the transactions that place a session write audit rows before and after
    the decision, so the two locks are taken in one order everywhere and no two placements can wait for each other.
    Without `locked` nothing is locked: a look that records no placement (`changes`) holds up no other decision."""
    if locked:
        lock_placements(connection, scope.shared)
    found = candidates(connection, scope)
    # only a session that runs on the subscription keeps it (no forced interruption); a session that waits on one does
    # not run on it, so the end of its wait is a new choice
    kept = (
        None if scope.waits else next((item for item in found if item.key == scope.keep and item.reason in KEPT), None)
    )
    chosen = kept or choose(found)
    if chosen is not None:
        return Step(
            FREE, chosen.source, chosen.key, offered=True, rank=chosen.rank, measured_at=chosen.measured_at
        ), found
    waiting = [(item.until, item.key) for item in found if item.reason in WAITED and item.until is not None]
    if not waiting:
        # used up or limited without a known end: tried again after `limits.PROBE` - a wait, never an order without
        # one (the outage of 2026-12-14: a used-up access whose release was unknown failed every running subagent)
        held = sorted((HELD.index(item.reason), item.key) for item in found if item.reason in HELD)
        if not held:
            return Step(MISSING), found
        retry = recheck(scope.now, limits.PROBE, scope.waiting)
        first = next(item for item in found if item.key == held[0][1])
        if first.reason != USED_UP:
            # blocked or refused by the runner: nothing a session could start on, only a time to look again
            return Step(UNUSABLE, until=retry), found
        return Step(USED_UP, first.source, first.key, retry, probe=True), found
    until, key = min(waiting)
    first = next(item for item in found if item.key == key)
    # the known release names the access; another one used up for a time nobody knows is tried again before it
    unknown = any(item.reason == USED_UP and item.until is None for item in found)
    again = recheck(scope.now, limits.PROBE, scope.waiting) if unknown else None
    return Step(USED_UP, first.source, first.key, until, again=again), found


# --- what the hub knows of a session ---


@dataclass(frozen=True)
class Facts:
    """A placed session as far as its access depends on it (the columns of `sessions` in `GET /v1/device/state`)."""

    session: UUID
    org: UUID
    owner: UUID
    device: UUID
    depth: int
    preference: str
    model: str | None
    """The model the access is decided for (`DECIDED_MODEL`); for a session of a further agent program the one the hub
    sends to its device (`facts_of`, `PROGRAM_MODELS`)."""
    required: bool
    settings: Settings
    platform_device: bool
    platform: PlatformState | None
    now: datetime
    obeys: bool = False
    """The runner of the device announced that it carries the access orders out (`model.access_order`)."""
    task: UUID | None = None
    running: str | None = None
    """The model the session runs, as its runner reported it (`hub.session.model_id`; None before its start)."""
    family: str | None = None
    """The provider family the session is bound to (`BOUND_FAMILY`; ADR-791, ADR-818 section 11), None while it is
    not bound: its first order with an access binds it (`bind`)."""
    bound: bool = False
    """The session's own row carries the binding (`hub.session.bound_family`): nothing is left to bind."""
    waiting: datetime | None = None
    """Until when the session's current order waits (`hub.session_access.wait`), None without an order and for one
    that does not wait: a time of the next try keeps to it (`recheck`)."""
    logs: bool = False
    """The session's task has read production logs (`LOGS_READ`): its accesses stay with the permitted provider
    families (ADR-775 section 3 as amended on 2026-12-23, `combinations.LOG_PROVIDERS`; `walk` with `logs`,
    `_logs_bar`)."""
    pinned: combinations.Combination | None = None
    """The combination the session's task is pinned to while it holds (ADR-1027, `pinning.effective`): its access
    kind is the preference and its family the binding (`facts_of`). None for a task without a pin and for one pinned
    to the first program while the feature is off."""
    unavailable: str | None = None
    """The detail the session fails with whatever is free (`pinning.Effective.unavailable`: `feature_off`; or
    `combinations.limit`: `subagents`, `profile`, `restore` for a session a further program cannot run yet - the hub
    refuses it before any device is asked, ADR-1027 section 13)."""
    relay_record: bool = False
    """For a task pinned to a relayed family: its owner holds a usable record of the pinned kind, sealed to a central
    executor (`relay.has_record`, the credential store's `has_usable`); False for every other session, and False
    without a read once production logs bar the family (`_logs_bar`)."""
    relay_served: bool = False
    """For a task pinned to a relayed family: the central model relay serves the session now (`relay.deployed`); False
    for every other session, and False without a read once production logs bar the family (`_logs_bar`)."""
    urgency: str = "normal"
    """The urgency of the session's task (`hub.task.urgency`): the threshold of the hold by urgency (ADR-1148,
    `urgency.rule.THRESHOLDS`)."""
    takes_further: bool = False
    """The runner of the device announced that it opens a further record of the second program an organization holds
    (`model.program_records`, ADR-1882): `_program_reads` reads those records only then."""
    takes_lent: bool = False
    """The runner of the device announced that it opens a record of the second program a person released
    (`model.program_personal`, ADR-1882): the same for those (`shared.lent`)."""
    takes_own: bool = False
    """The runner of the device, and the central executors that may serve its model traffic, announced that they open a
    further record its owner uses for the own sessions (`subscriptions.own`, `shared.TAKES_OWN`): only then those
    records are candidates of the step `subscription` (`Reader.owned`)."""
    admin_on: bool = False
    """The switch `admin_private_accesses` of the configuration the decision runs with (`facts_of`: the settings
    `agent_hub.scheduler.settings` bound, without which no decision is made, as for the pin and `open_pull_guard`):
    whether `admin_served` asks the rule of an admin's private organization (ADR-1907)."""
    root_key: bytes = field(default=b"", repr=False, compare=False)
    """The platform root key that judges the central executors (the relay of a relayed family, `relay.deployed`);
    empty: no executor is valid."""
    verified: Pass | None = field(default=None, repr=False, compare=False)
    """The pass of the decision (`Pass`): how the verified platform state is read (once per pass, for a platform device
    and for the notice of an outage) and the kept figures of the urgency rule it read (`urgency.rule.Kept`, once per
    organization and pass). None: facts made without a pass (`_once` gives them one)."""


LOGS_READ = (
    "EXISTS (SELECT 1 FROM hub.log_query q WHERE q.task_id = s.task_id AND (q.outcome = 'ok' OR q.outcome IS NULL))"
)
"""SQL over a session `s`: its task has read production logs - a log query of the task answered or has not finished
(the rule of `logs_read` in the device state, `agent_hub.sessions.device_state.LOGS_READ_OUTCOME`, and of a refused
claim, `agent_hub.loki.claims.READ`); the record is never deleted, so the mark outlives the task's close."""
SETTING_MODEL = "s.subagent_setting_model"
"""SQL over a session `s`: the model of the task owner's setting for subagents the hub kept with a child session when
it created it (`settings.subagent_model_id`, ADR-1032; `agent_hub.operations.children.create_child`). NULL for a main
session, for a child whose request named a model, for every child of a task handled by `orchestrator` (the hub does
not read the setting there, ADR-1012 section 4) and while the setting was null."""
OWN_PROGRAM = "sc.session_id IS NOT NULL"
"""SQL over a session `s` with its own combination joined as `sc` (`review_child.SESSION_PIN`): it runs that one and
not its task's (`agent_hub.agents.review_child`, `agent_hub.agents.choice.for_child`), so neither its task's model nor
its parent's binding is one of its program."""
CHOSEN_MODEL = (
    "s.requested_model IS NOT NULL OR " + SETTING_MODEL + " IS NOT NULL"
    " OR (t.model_id IS NOT NULL AND NOT t.model_by_role) OR " + OWN_PROGRAM
)
"""The session's model is named for it: its `subagent.request` asked for one or the hub chose the executor model of
an orchestrator task's subagent (`requested_model`), its owner's setting for subagents named one (ADR-1032), a
person chose the task's model, or it runs a program of its own (`OWN_PROGRAM`); such a session takes no
binding of its parent's. A role model on the task (`model_by_role`, ADR-1012 section 4) is a preference and blocks
nothing: a child nobody named a model for takes its parent's binding (ADR-791 section 2), so a task never mixes
provider families without a model someone chose."""
REQUIRED_MODEL = (
    "CASE WHEN s.requested_model IS NOT NULL THEN NOT s.requested_by_role"
    " WHEN " + SETTING_MODEL + " IS NOT NULL THEN true"
    " ELSE t.model_id IS NOT NULL AND NOT t.model_by_role AND NOT (" + OWN_PROGRAM + ") END"
)
"""A person chose the model the session runs on, so it is required (ADR-641 section 2) - judged for the model
`COALESCE(s.requested_model, s.subagent_setting_model, t.model_id, ...)` picks: the request's model when there is one
(required unless it is the executor model the hub chose, `requested_by_role`), else the model of the owner's setting
for subagents (always required, ADR-1032 section 3), else the task's (required unless it is a role model,
`model_by_role`). A role model or an executor model the hub chose (ADR-1012 section 4) is a preference, like the
owner's default, also on a task whose model a person chose: the access fallback still applies and an older device may
run the session."""
BOUND_FAMILY = "COALESCE(s.bound_family, f.bound_family, CASE WHEN NOT (" + CHOSEN_MODEL + ") THEN p.bound_family END)"
"""The provider family a session is bound to (ADR-791; `f` the session it continues, `p` its parent): its own binding,
else the binding of the session it continues after a device failure or a failed attempt (`failover_of`), else - for a
child session nobody chose a model for - the binding of its parent, so a task never mixes provider families without a
model someone chose (ADR-791 section 2). Null while none of them is bound."""
BOUND_MODEL = (
    "CASE WHEN s.bound_family IS NOT NULL THEN s.bound_model_id WHEN f.bound_family IS NOT NULL THEN f.bound_model_id"
    " WHEN NOT (" + CHOSEN_MODEL + ") THEN p.bound_model_id END"
)
"""The model of that binding (null: the family's default model), from the same session as `BOUND_FAMILY`."""
DECIDED_MODEL = (
    "CASE WHEN " + BOUND_FAMILY + " IS NOT NULL THEN " + BOUND_MODEL + ""
    " ELSE COALESCE(s.requested_model, " + SETTING_MODEL + ", CASE WHEN NOT (" + OWN_PROGRAM + ") THEN t.model_id END,"
    " u.model_id) END,"
    " CASE WHEN " + BOUND_FAMILY + " IS NOT NULL THEN " + BOUND_MODEL + " IS NOT NULL ELSE " + REQUIRED_MODEL + " END"
)
"""The model the hub decides a session's access for, and whether it is required. A bound session runs the model it
is bound to, as a required model - the family's default, no model and not required, when it is bound to none -,
whatever the task and the owner name now (ADR-791: a session never changes its model). An unbound one (ADR-641
section 2, ADR-1032 section 2): the model its `subagent.request` asked for, else - for a child session - the model of
its owner's setting for subagents (`SETTING_MODEL`, always required), else the task's - the request's and the task's
required when a person chose them, a preference when the hub chose them as a role or executor model
(`REQUIRED_MODEL`, ADR-1012 section 4) -, else the owner's default, a preference. The setting comes before the task's
model on purpose: a strong main agent on the task's model, cheaper children. (Not `MODEL`: that is the trigger of a
decision made again for a task's model.)"""
BINDING_JOINS = " LEFT JOIN hub.session f ON f.id = s.failover_of LEFT JOIN hub.session p ON p.id = s.parent_session_id"
PINNED_JOIN = (
    " LEFT JOIN hub.task_combination c ON c.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
)
"""The combination of the session's task (ADR-1027): every session of the task - a restart, a successor, a recovery
attempt, a subagent - reads the same row; and, read first, the own combination of a subagent that has one (`sc`): a
review subagent of the accepted second program (ADR-1882, `agent_hub.agents.review_child`), or one the hub chose the
other program for (`agent_hub.agents.choice.for_child`)."""
PROGRAM_MODELS = (
    "ARRAY[s.requested_model, "
    + SETTING_MODEL
    + ", CASE WHEN "
    + OWN_PROGRAM
    + " THEN sc.model_id ELSE t.model_id END]"
)
"""SQL over `PINNED_JOIN`: the models named for a session of a further agent program, the first one first: its
request's, that of its owner's setting for subagents, and its own combination's or - only without one (`OWN_PROGRAM`) -
its task's; never the owner's default. The device state reads the same (`agent_hub.sessions.device_state.SESSIONS_SQL`).
The session runs the first one of its family, else the family's default (`programs.session_model`)."""
_SESSION = (
    "s.org_id, s.owner_id, s.device_id, s.depth, COALESCE(u.model_access, 'auto'), " + DECIDED_MODEL + ","
    " COALESCE(u.fallback_own_to_dfx, false), COALESCE(u.fallback_operator_to_platform, true), t.model_consent,"
    " d.kind = 'platform', %s = ANY(d.features), s.task_id, s.model_id, " + BOUND_FAMILY + ","
    " s.bound_family IS NOT NULL, (SELECT a.wait->>'until' FROM hub.session_access a WHERE a.session_id = s.id),"
    " " + LOGS_READ + ", COALESCE(sc.agent_program, c.agent_program), COALESCE(sc.provider_family,"
    " c.provider_family), COALESCE(sc.access_kind, c.access_kind),"
    " COALESCE(s.agent_profile, t.agent_profile) IS NOT NULL,"
    " s.failover_of IS NOT NULL OR s.moved_from IS NOT NULL, t.urgency, %s = ANY(d.features), %s = ANY(d.features),"
    " " + PROGRAM_MODELS + ", " + shared_rule.TAKES_OWN.format(dv="d") + ""
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id JOIN hub.device d ON d.id = s.device_id"
    " LEFT JOIN hub.user_settings u ON u.user_id = s.owner_id" + BINDING_JOINS + PINNED_JOIN + " WHERE s.id = "
)
SESSION = "SELECT " + _SESSION + "%s"
SESSIONS = "SELECT s.id, " + _SESSION + "ANY(%s)"
"""`SESSION` of several sessions at once, each row behind its session's ID (`Piece`)."""
SESSION_FEATURES = (MODEL_ACCESS_ORDER, PROGRAM_RECORDS, PROGRAM_PERSONAL)
"""The device features `SESSION` asks for, in its order: `Facts.obeys`, `takes_further`, `takes_lent`."""
MODEL_OF = (
    "SELECT " + DECIDED_MODEL + ", " + SETTING_MODEL + ", " + BOUND_FAMILY + ", " + PROGRAM_MODELS + ""
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " LEFT JOIN hub.user_settings u ON u.user_id = s.owner_id" + BINDING_JOINS + ""
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id WHERE s.id = %s"
)


def rehearse(connection: Connection, unknown: UUID, now: datetime) -> None:
    """The reads of the decision for a new session among the organization's subscriptions planned ahead, for a session,
    organization and record nobody has (`agent_hub.operations.rehearsal`)."""
    keys = [str(unknown)]
    connection.execute(SESSION, (*SESSION_FEATURES, unknown)).fetchone()
    shared_rule.admin_orgs(connection, unknown, unknown, on=True, device=unknown)
    opening.substitutes(connection, unknown, None, lambda: None)
    kinds = sorted(shared_rule.KINDS)  # the parameters `candidate_rows.read` sends, each in the same type
    listed = {"org": unknown, "org_text": str(unknown), "platform": False, "key_id": "-", "kinds": kinds}
    connection.execute(candidate_rows.READ, listed, binary=True).fetchall()
    needing_login(connection, [unknown])
    shared_rule.own_used(connection, [unknown], walk_kinds())
    limits.active_sent(connection, keys, now)()
    released_owners_sent(connection, unknown, keys)()
    limits.rate_limited_sent(connection, unknown, keys, now)()
    limits.probation_sent(connection, keys, now)()
    assigned.sent(connection, unknown, keys, {}, now)()
    connection.execute(MODEL_OF, (unknown,)).fetchone()


def running(
    catalog: ModelCatalog | None,
    decided: tuple[str | None, bool],
    named: Sequence[str | None],
    family: str | None,
) -> tuple[str | None, bool]:
    """The model a session of the first program runs in place of `decided` (`DECIDED_MODEL`: model and whether it is
    required): `decided` itself unless its provider retired it (`ModelCatalog.retired`); then the first of the models
    `named` for the session (`PROGRAM_MODELS`) the catalog allows for an access kind of the family it is bound to
    (`family`, None: of any), else none - the default of its access. Never a required one, so no access is barred for
    it. The rule of a further program (`programs.session_model`) for the first one: every reader of the model asks
    here - the access decision, a child's registration answer and the device state -, so they name the same."""
    model, required = decided
    if model is None or catalog is None or not catalog.retired(model):
        return model, required
    kinds = [kind for kind, owner in FAMILIES.items() if family is None or owner == family]
    left = (item for item in named if item is not None and any(item in catalog.allowed.get(k, ()) for k in kinds))
    return next(left, None), False


def model_of(connection: Connection, session: UUID | str) -> dict[str, Any]:
    """`child_model` of a registration answer (ADR-818 section 5): `{model_id, required}`, the model the hub decided
    the access of the session `session` for (`DECIDED_MODEL`, the columns `decide` reads) and whether it is required.
    The child's runner starts it on exactly that model - the access order was made for it -, as a required model
    where the hub says so, also for a child that names no model itself: the model of its owner's setting for
    subagents (ADR-1032), else the task's model, is required (ADR-641 section 2). The caller reads it after
    `decide`, which binds the child with an order that names an access (`bind`): then it is the model of the
    child's binding (`bound_model`) - the decided model when the catalog of the ordered kind allows it, also the
    owner's default, and then required; the model of the binding it took over from its parent; else the default
    of the kind, which is no model (and not required) for a subscription or an API key. `model_id` null otherwise:
    the order bound nothing, and neither the request,
    the setting for subagents, the task nor the owner names a model. `source` `subagent_setting` (ADR-1032 section
    3) only for a child that runs the model of its owner's setting for subagents - always a required model, bound or
    not, because only a kind whose catalog allows it is ordered for it -, so its runner can say where the model came
    from when no access serves it; absent for every other model."""
    row = connection.execute(MODEL_OF, (session,)).fetchone()
    assert row is not None  # the caller created the session in this transaction
    known = bound.access()
    model, required = running(None if known is None else known.catalog, (row[0], bool(row[1])), row[4], row[3])
    found: dict[str, Any] = {"model_id": model, "required": required}
    if row[2] is not None and model == row[2]:  # not while another one runs in place of a retired one
        found["source"] = SUBAGENT_SETTING
    return found


Verified = Callable[[Connection], PlatformState | None]
"""The verified platform state for the decisions of one pass (`platform_once`)."""


class Pass:
    """What the decisions of one pass or request read once, however many sessions they decide for (ADR-1191 section 4):
    the verified platform state (`read`, called at the first ask), the organizations' kept figures of the urgency
    rule (`figures`, `urgency.rule.Kept`: one indexed read per organization, no computation) and the open holds of the
    sessions it decides for (`holds`, `urgency.store.Holds`: one statement for the sessions the pass names). A
    `Verified`."""

    def __init__(self, read: Verified) -> None:
        self._read = read
        self._found: list[PlatformState | None] = []
        self.figures = urgency.Kept()
        self.holds = urgency_store.Holds()
        self.store = True
        """False: `pool_org` writes no prepared row (`Scope.store`), for a caller that takes the audit lock only
        later."""
        self.shared: dict[Any, Any] | None = None
        """While `decide_again` decides for several sessions in one transaction, and for the looks of one pass of the
        periodic review (`agent_hub.models.occasions`), what no decision writes, read once:
        the organizations' subscriptions as `_shared` reads them (`OrgReads`), the drafts per device and model family
        with the owners the device may open (`_shared`), an owner's own record (`has_record`) and duplicate
        account (`_walked`), the limits and the records on probation of the same keys (`candidates`), and that the
        transaction holds the two locks of `pool`. None outside such a pass: every decision reads them itself."""
        self.piece: Piece | None = None
        """Only while a look of a pass runs (`changes`): the rows of the sessions the pass looks at next, read in
        sets (`Piece`). None for every decision: `decide_again` reads each row itself under its locks."""

    def __call__(self, connection: Connection) -> PlatformState | None:
        if not self._found:
            self._found.append(self._read(connection))
        return self._found[0]


def platform_once(root_key: bytes) -> Pass:
    """The verified platform state, read and verified once for every decision of one pass (the periodic review
    decides for many sessions in a row), with the kept figures of the urgency rule read once per organization."""
    return Pass(lambda connection: platform_state(connection, root_key))


def _pass(verified: Verified | None, root_key: bytes) -> Pass:
    """The pass of `verified`, or a new one for a caller that brings none (or only a way to read the state)."""
    if isinstance(verified, Pass):
        return verified
    return Pass(verified) if verified is not None else platform_once(root_key)


PIECE = 100
"""How many sessions the looks of a pass read in one set (`Piece`): at the volume of 2027-01-02 (2,124 sessions due,
`tests/platform/hub/models/test_access_review_timing.py`) each of its statements stays far below the maximum of one
statement (ADR-1191), and a piece is looked through in well under `FRESH_SECONDS`."""
PIECE_AFTER = 4
"""The size of the first piece after a decision of the pass (`agent_hub.models.occasions.Looks.decided`)."""
FRESH_SECONDS = 5.0
"""How old the rows of a `Piece` may get before a look reads them again (`agent_hub.models.occasions.Looks`)."""


class Piece:
    """What the looks at some sessions of one pass read by the session's ID alone, read in sets: one statement each
    for the facts (`SESSIONS`), the current orders (`CURRENTS`), what the runners reported (`RUNS_OF`) and the
    sessions' own rows of the count of KONZEPT E-73 (`assigned.Placed`), instead of four to five statements per
    session (ADR-1191 section 4). `facts_of`, `changes`, `_gateway`, `_running`, `_former`, `candidates` and
    `own_used` take a session's rows from here while a look of the pass runs (`Pass.piece`) - the same columns of the
    same rows, so the look judges exactly as one that reads by itself.

    The rows are read a little before the look that uses them, not in its own statement. That is sound for a look and
    only for a look: it records nothing, whoever gets True decides again under the locks and reads every row itself
    (`decide_again` never sees a piece), and a session whose row changed in between is looked at again by the
    occasion of that change or by the next pass, as for a change right after a look that read by itself. The pass
    bounds the age all the same: a piece holds at most `PIECE` sessions, and it is read again after `FRESH_SECONDS`
    and after every decision the pass makes (`agent_hub.models.occasions.Looks`). Every other read of a look - the
    limits, the organization's subscriptions, the rule's figures - is made by the look itself as before."""

    def __init__(self, connection: Connection, sessions: Sequence[UUID], now: datetime) -> None:
        asked = list(sessions)
        self.now = now
        rows = connection.execute(SESSIONS, (*SESSION_FEATURES, asked)).fetchall()
        self.sessions: dict[UUID, Sequence[Any] | None] = dict.fromkeys(asked)
        self.sessions.update({UUID(str(row[0])): row[1:] for row in rows})
        self.orders: dict[UUID, Sequence[Any] | None] = dict.fromkeys(asked)
        self.orders.update({UUID(str(row[0])): row[1:] for row in connection.execute(CURRENTS, (asked,)).fetchall()})
        self.runs = {UUID(str(row[0])): row[1:] for row in connection.execute(RUNS_OF, (asked,)).fetchall()}
        self.placed = assigned.Placed(connection, asked, now)

    def holds(self, session: UUID | str, now: datetime) -> bool:
        """Whether the piece read the rows of `session` for a look at `now`."""
        return now == self.now and UUID(str(session)) in self.sessions


def _piece(verified: Verified | None, session: UUID | str, now: datetime) -> Piece | None:
    """The piece of the caller's pass when it holds the rows of `session` (`Piece.holds`), else None."""
    piece = verified.piece if isinstance(verified, Pass) else None
    return piece if piece is not None and piece.holds(session, now) else None


def _runs(connection: Connection, facts: Facts) -> Sequence[Any]:
    """The row of `RUNS` of the session, from the piece of its pass when that holds it."""
    piece = _piece(facts.verified, facts.session, facts.now)
    row: Sequence[Any] | None = (
        connection.execute(RUNS, (facts.session,)).fetchone() if piece is None else piece.runs.get(facts.session)
    )
    assert row is not None  # `facts_of` found the session
    return row


def facts_of(
    connection: Connection, session_id: UUID | str, now: datetime, root_key: bytes, verified: Verified | None = None
) -> Facts | None:
    """The facts of a session that is placed on a device, None for any other. `verified`: the platform state of the
    caller's pass instead of one verified for this session; while a look of that pass runs, its `Piece` holds the
    row."""
    piece = _piece(verified, session_id, now)
    row = (
        connection.execute(SESSION, (*SESSION_FEATURES, session_id)).fetchone()
        if piece is None
        else piece.sessions[UUID(str(session_id))]
    )
    if row is None:
        return None
    # the operator's subscriptions reach platform devices only (`agent_hub.subscriptions.device_state`)
    read = _pass(verified, root_key)
    platform = read(connection) if row[10] else None
    known = bound.access()
    held = pinning.effective(combinations.find(row[18], row[19], row[20]), OFF if known is None else known.features)
    pinned = held.combination
    # a session a further program cannot run yet (ADR-1027 section 13): a subagent, a profile, a restoring re-placement
    limited = (
        None if pinned is None else combinations.limit(pinned.program, depth=row[3], profile=row[21], continues=row[22])
    )
    # a model the provider retired is passed over (`running`); a further program's below, by its family's table
    decided = running(None if known is None else known.catalog, (row[5], bool(row[6])), row[26], row[14])
    logs = bool(row[17])
    # a family production logs bar gets no access whatever its record and relay say (`_fixed`): neither is asked then
    relayed = pinned if pinned is not None and pinned.relayed and not _barred(logs, pinned) else None
    return Facts(
        session=UUID(str(session_id)),
        org=row[0],
        owner=row[1],
        device=row[2],
        depth=row[3],
        # a pinned task's access kind and family hold whatever the owner's preference says (ADR-1027)
        preference=row[4] if pinned is None else pinned.kind,
        # a further program's session runs what the device state names, never the owner's default model: a limit of a
        # refused model is kept under that name
        model=(
            decided[0]
            if pinned is None or not pinned.further
            else programs.session_model(pinned.family, *row[26], kind=pinned.kind)
        ),
        required=decided[1],
        settings=Settings(own_to_dfx=row[7], operator_to_platform=row[8], consent=row[9]),
        platform_device=bool(row[10]),
        platform=platform,
        now=now,
        obeys=bool(row[11]),
        task=row[12],
        running=row[13],
        family=row[14] if pinned is None else pinned.family,
        bound=bool(row[15]),
        # the time the order waits for, without the session's offset (`spread`): a time of the next try keeps to it
        waiting=None if row[16] is None else parse_time(row[16]) - offset(session_id),
        logs=logs,
        pinned=pinned,
        unavailable=held.unavailable or limited,
        relay_record=relayed is not None and relay.has_record(connection, row[1], relayed, root_key),
        relay_served=relayed is not None and relay.deployed(connection, relayed, row[2], root_key, relay_online(now)),
        urgency=row[23],
        takes_further=bool(row[24]),
        takes_lent=bool(row[25]),
        takes_own=bool(row[27]),
        admin_on=known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES),
        root_key=root_key,
        verified=read,
    )


def relay_online(now: datetime) -> central_relay.Online:
    """The hub time and the online window an executor must be within to serve the relay (#1030's `Online`)."""
    return central_relay.Online(now, online_window())


def has_record(connection: Connection, owner: UUID, kind: str, kept: dict[Any, Any] | None = None) -> bool:
    """The owner has an own (primary) record of the credential kind. `kept`: the reads of a pass of `decide_again`
    (`Pass.shared`), where the answer is read once per owner and kind - no decision writes a record."""
    key = ("record", owner, kind)
    if kept is not None and key in kept:
        return bool(kept[key])
    row = connection.execute(
        "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary", (owner, kind)
    ).fetchone()
    if kept is not None:
        kept[key] = row is not None
    return row is not None


ORG_RECORD = (
    "SELECT c.id FROM hub.credential c WHERE c.owner_id = %s AND c.kind = %s AND c.owner_kind = 'org' AND c.is_primary"
    " AND " + shared_rule.SERVES_OWNER.format(c="c")
)
"""The organization's one record of a kind it holds as its primary record (`records.ORG_PRIMARY_KINDS`, ADR-1882 as
amended) while its use names the organization, as the one rule releases it: one probe of the unique index
`credential_owner_primary` and one of the use's primary key."""


def org_record(connection: Connection, org: UUID, kind: str, kept: dict[Any, Any] | None = None) -> UUID | None:
    """The ID of the organization's primary record of `kind` (`ORG_RECORD`), None without one. `kept`: the reads of a
    pass of `decide_again` (`Pass.shared`), where the answer is read once per organization and kind."""
    key = ("org_record", org, kind)
    if kept is not None and key in kept:
        known: UUID | None = kept[key]
        return known
    row = connection.execute(ORG_RECORD, (org, kind)).fetchone()
    found = None if row is None else UUID(str(row[0]))
    if kept is not None:
        kept[key] = found
    return found


def released_owners(connection: Connection, device: UUID, owners: Iterable[UUID | str]) -> set[UUID]:
    """The one rule that releases a subscription of an owner to a session on `device` (ADR-1882 amendment of
    2026-12-23): the owners among `owners` whose records the session's device opens (`eligibility.eligible_owners`:
    users the device is eligible for, organizations whose credential key it holds, `ORG_KEY_HOLDER`). The further
    subscriptions of an organization of either program (`_shared`, `_served`) are released by exactly this function, so
    they change together - also when gate 3 of central-executor.md section 13.1 brings the relay of KONZEPT E-95: that
    change is made here, for both, never for one of them alone."""
    return released_owners_sent(connection, device, owners)()


def released_owners_sent(connection: Connection, device: UUID, owners: Iterable[UUID | str]) -> Callable[[], set[UUID]]:
    """`released_owners` in two steps (as `limits.rate_limited_sent`): sent now, read by the call of the result."""
    return eligible_owners_sent(connection, device, owners)


def _shut_until(connection: Connection, facts: Facts, held: Iterable[limits.Limit]) -> datetime | None:
    """Until when the session's device cannot use an own record its owner has, for every program (module docstring):
    `RECHECK` from now while it cannot open it (no `CK`), else the end of its runner's refusal among the record's limits
    `held` (`limits.refuse`); None when it can."""
    if not is_eligible(connection, facts.device, facts.owner):
        return recheck(facts.now, RECHECK, facts.waiting)
    return limits.refused_by(held, {facts.device}, facts.now, facts.session)


def own_step(connection: Connection, facts: Facts, step: str, model: str | None = None) -> Step:
    """The owner's own access of a step (module docstring), for either agent program: the subscription is used up by the
    rule of "My subscriptions" with its latest limit and the limit the hub keeps centrally (`quotas.own_release`), for a
    required model with the week of its family, and - while that rule finds it usable - while it refused the session's
    model (`limits`, HOT-26); an API key never is.
    A subscription its provider refused (`401`/`403`, `limits.BLOCKED`) or whose current version needs a login
    (`own_refusal`) is `refused`, with the release it has besides that: no access for any session (`walk`), on whatever
    device - asked before the device is, so a dead record bars nothing where the device cannot use it either
    (`Step.shut`). Any other record the device cannot open, or that its runner refused while the refusal holds
    (`limits.refuse`), is not usable there (`_shut_until`).
    `model`: the model the session runs on a subscription (`Reader.model`, None: the subscription's default) - the
    one check of the model for the owner's own subscription and for the organization's (`Scope.model`). A session of the
    second program names only other records and keys (`_program`): the record of its family's kind, its limits under the
    family's key (`limits.own_key`, `limits.own_api_key` with the family) and its reading (`store.family_reading`)."""
    program = _program(facts)
    family = None if program is None else program.family
    kind = record_kind(step, family)
    if not has_record(connection, facts.owner, kind, None if facts.verified is None else facts.verified.shared):
        return Step(MISSING)
    own = (limits.own_key if step == "subscription" else limits.own_api_key)(facts.owner, family)
    # one read of the record's limits serves the runner's refusal, the release and the marks of its provider
    held = limits.active(connection, [own], facts.now).get(own, [])
    why = own_refusal(connection, facts.owner, held, kind) if step == "subscription" else None
    shut = _shut_until(connection, facts, held)
    if shut is not None and why is None:
        return Step(UNUSABLE, until=shut)
    if step == "api_key":
        return Step(FREE)
    reading = (
        reading_of(connection, facts.owner, facts.owner, True)
        if family is None
        else family_reading(connection, facts.owner, family)
    )
    windows = [] if reading is None else reading["windows"]
    week = quotas.model_family(model) if facts.required and model is not None else None
    # the release besides a block: a block has none; the block itself is read above (`own_refusal`)
    release = quotas.own_release(
        connection, facts.owner, windows, facts.now, family=week, blocked=False, held=held, program=family
    )
    refused = [
        limit.until
        for limit in held
        if limit.kind == limits.REFUSED_MODEL and limit.model == model and limit.until is not None
    ]
    # the state of the whole subscription first, a refusal of the session's model only while that is not used up - as
    # the organization's subscriptions are judged (`candidates`, `KEPT`): the refusal neither moves its release nor
    # makes an unknown one known
    latest = release if release is not None else max(refused, default=None)
    # a release that is not after `now` is unknown (`quotas.subscription_state` answers `now` for a limit without a
    # known end): the subscription is used up and no time is named, as `candidates` and the model picker
    # (`choice._release`) read it - never a wait until a time that has passed already
    until = latest if latest is not None and latest > facts.now else None
    # used up - for a time nobody knows: tried again after `limits.PROBE`, a wait and never an order without one
    probe = latest is not None and until is None
    retry = recheck(facts.now, limits.PROBE, facts.waiting) if probe else until
    if why is not None:
        # its provider refused the current version (`401`/`403`), or that version needs a login: no access for any
        # session, and no release time, until the record changes - with the time of the next try when it is used
        # up besides for a time nobody knows
        return Step(REFUSED, until=retry, lasting=probe, probe=probe, why=why, shut=shut)
    if latest is not None:
        # used up only because it refused the session's model: the wait names that reason, as a subscription of the
        # organization that refuses the model does (`Reader.former`, `REASON_WHY`) - for both agent programs alike
        return Step(USED_UP, until=retry, probe=probe, why=REFUSES_MODEL if release is None else None)
    # the sessions on it are counted only where it is compared (`Reader._weighed`)
    fable = model is not None and quotas.model_family(model) == quotas.FABLE
    figures, read_at = _read_at(reading)
    free = product(figures, facts.now, fable=fable)
    return Step(FREE, rank=free, measured_at=None if free is None else read_at, free=free)


def own_used(connection: Connection, facts: Facts) -> int:
    """How many other sessions count for the owner's marked subscription of the session's program
    (`agent_hub.models.assigned`)."""
    program = _program(facts)
    key = limits.own_key(facts.owner, None if program is None else program.family)
    piece = _piece(facts.verified, facts.session, facts.now)
    if piece is not None:  # a look of a pass: the same count from its set reads (`assigned.Placed`)
        return piece.placed.sent(connection, facts.session, [key], {})()[key].count
    return assigned.sessions(connection, facts.session, [key], {}, facts.now)[key].count


OWN_NEEDS_LOGIN = (
    "SELECT 1 FROM hub.credential c WHERE c.owner_id = %s AND c.kind = %s AND c.is_primary"
    f" AND (NOT ({LOGGED_IN}) OR EXISTS (SELECT 1 FROM hub.subscription_need n WHERE n.credential_id = c.id"
    f" AND {LOGIN_CAUSES}))"
)
"""The owner's own subscription record needs a login: its owner logged out of it (`records.LOGGED_IN`), which no device
reports, or `NEEDS_LOGIN` holds for the primary record - a report of its measuring device made since its newest version
was stored. A renewal or a login stores a new version, which ends the report; only a login ends the logout."""


def own_refusal(connection: Connection, owner: UUID, held: Iterable[limits.Limit], kind: str) -> str | None:
    """Why the owner's own subscription is no access for any session (module docstring), None while it may serve:
    `blocked` while its provider's refusal of its current version holds (`held`: the limits of `limits.own_key` that
    hold now; a block ends with the record's next version, `limits.renewed`, or - while it is not confirmed - a
    readable reading of the current one, `limits.read`), else `token` while its current version needs a login
    (`OWN_NEEDS_LOGIN`). The one check of the decision (`own_step`) and the model picker (`agent_hub.models.choice`).
    `kind`: the credential kind of the subscription (`record_kind`)."""
    if any(limit.kind == limits.BLOCKED for limit in held):
        return BLOCKED
    return TOKEN if connection.execute(OWN_NEEDS_LOGIN, (owner, kind)).fetchone() is not None else None


OWN_LOGGED_OUT = (
    "SELECT 1 FROM hub.credential c WHERE c.owner_id = %s AND c.kind = ANY(%s)"
    f" AND NOT ({LOGGED_IN}) AND (c.is_primary OR {shared_rule.SERVES_OWNER.format(c='c')}) LIMIT 1"
)
"""The owner logged out of an own subscription of any agent program, the marked one or one whose use names the own
sessions (`shared.own_used`): the owner's records by the index `credential_owner_kinds`, and one probe of the use's
primary key for each logged-out one."""


def logged_out(connection: Connection, owner: UUID, kept: dict[Any, Any] | None = None) -> bool:
    """The owner logged out of an own subscription, of whichever agent program (`OWN_LOGGED_OUT`): without the crossing
    it bars the paid DFX access (`Reader.ended`, the model picker `agent_hub.models.choice` and
    `agent_hub.scheduler.reach.paid_barred`). `kept`: as for `has_record`, read once per owner."""

    def read() -> bool:
        return connection.execute(OWN_LOGGED_OUT, (owner, sorted(SUBSCRIPTION_KINDS))).fetchone() is not None

    return bool(_kept({} if kept is None else kept, ("logged_out", owner), read))


def platform_step(connection: Connection, facts: Facts) -> Step:
    """DFX access on the session's device: the platform key of a platform device, or a live per-device DFX key of the
    organization on an org device (ADR-081 section 7) - used up while the hub keeps a limit for that key (its `402`,
    `limits`), and not usable while the runner of the device refused it (`limits.refuse`)."""
    access = limits.platform_key(facts.device) if facts.platform_device else limits.dfx_key(facts.device)
    refused = limits.refused(connection, access, facts.device, facts.now, facts.session)
    if refused is not None:
        return Step(UNUSABLE, until=refused)
    if facts.platform_device:
        return Step(FREE, offered=True)
    if not any(key["org_id"] == str(facts.org) for key in dfx.held(connection, facts.device)):
        return Step(MISSING)
    limit = limits.of(connection, access, facts.now)
    return Step(FREE, offered=True) if limit is None else Step(USED_UP, until=limit.until)


def further_own(connection: Connection, scope: Scope, *, locked: bool = True) -> tuple[Step, list[Candidate]]:
    """The step of the records the owner uses for the own sessions besides the marked one (`Scope.own`), chosen among
    each other as the organization's subscriptions are (`pool`), and every candidate for the log. What serves nobody now
    is said as `own_step` says it of the marked record: `missing` without such a record; `refused` when each of them is
    blocked by its provider or needs a login, so that none bars another access; else `unusable` until the next try,
    while the device cannot open one or its runner refused it."""
    if not _kept_reads(connection, scope).releases:
        return Step(MISSING), []
    found, candidates = pool(connection, scope, locked=locked)
    if found.state in (FREE, USED_UP):
        return replace(found, offered=False), candidates
    reasons = {candidate.reason for candidate in candidates}
    if reasons <= {BLOCKED, TOKEN}:
        return Step(REFUSED, why=BLOCKED if BLOCKED in reasons else TOKEN), candidates
    return Step(UNUSABLE, until=recheck(scope.now, RECHECK, scope.waiting)), candidates


STATES = (FREE, USED_UP, UNUSABLE, REFUSED, MISSING)
"""The states of an own step, the one that serves the session best first (`best_own`)."""


def best_own(marked: Step, further: Step, *, keep: str | None = None, on_marked: bool = False) -> Step:
    """The one of the owner's own subscriptions the session runs on: `marked` is the marked record (`own_step`),
    `further` the best of the others (`further_own`). Of two free ones the one the session runs on already (`keep`, or
    `on_marked`), else the one with the higher share (`outranks`; the marked one at a tie); of two used-up ones the one
    that is free again first, one with a known release before one without; else the one in the better state. While none
    is free, the session looks again when the other one may serve before that (`Step.again`)."""
    if marked.state == further.state == FREE:
        if on_marked:
            return marked
        if keep is not None and further.key == keep:
            return further
        return further if outranks(further.rank, marked.rank) else marked
    best, other = marked, further
    if marked.state != further.state:
        best, other = sorted((marked, further), key=lambda step: STATES.index(step.state))
    elif marked.until is not None and further.until is not None:
        best, other = sorted((marked, further), key=lambda step: (step.probe, step.until))
    if best.state == FREE or best.until is None or other.state not in (USED_UP, UNUSABLE):
        return best
    sooner = [at for at in (best.again, other.until, other.again) if at is not None and at < best.until]
    return replace(best, again=min(sooner)) if sooner else best


ORCHESTRATOR_ORG = (
    "SELECT o.private AND EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = o.id AND m.principal_id = %(owner)s"
    " AND m.kind = 'user' AND m.removed_seq IS NULL) AND (SELECT count(*) FROM hub.org_member m"
    " WHERE m.org_id = o.id AND m.kind = 'user' AND m.removed_seq IS NULL) = 1 FROM hub.org o WHERE o.id = %(org)s"
)
"""The session's organization is the private organization of its owner, the owner its only active user member."""
OWNER_ORGS = (
    "SELECT d.principal_id::text, m.org_id FROM hub.org_member m JOIN hub.org_member d ON d.org_id = m.org_id"
    " AND d.principal_id = ANY(%(devices)s::uuid[]) AND d.removed_seq IS NULL WHERE m.principal_id = %(owner)s"
    " AND m.kind = 'user' AND m.removed_seq IS NULL AND m.org_id <> %(org)s ORDER BY m.org_id"
)
"""`(device, organization)` for every other organization the owner is an active user member of in which one of the
devices acts, by the organization's ID."""


def orchestrator_orgs(
    connection: Connection, org: UUID | str, owner: UUID | str, devices: Iterable[UUID | str]
) -> dict[str, list[UUID]]:
    """By device of `devices`, the organizations whose subscriptions may serve a hosted orchestrator of `owner` in
    `org` there, by ID: the one rule of the decision (`pool_org`, for its one device) and of the placement
    (`agent_hub.scheduler.reach`, for every candidate). Empty unless `org` is the private organization of `owner`; a
    device that acts in no such organization is left out."""
    private = connection.execute(ORCHESTRATOR_ORG, {"owner": owner, "org": org}).fetchone()
    if private is None or not private[0]:
        return {}
    return acting_orgs(connection, org, owner, devices)


def acting_orgs(
    connection: Connection, org: UUID | str, owner: UUID | str, devices: Iterable[UUID | str]
) -> dict[str, list[UUID]]:
    """By device of `devices`, the organizations other than `org` the owner is an active user member of in which it
    acts, by ID (`OWNER_ORGS`); a device that acts in none is left out. The choice of a new hosted orchestrator's
    program asks it as well (`agent_hub.agents.hosted_choice`)."""
    names = {"owner": owner, "org": org, "devices": [str(device) for device in devices]}
    found: dict[str, list[UUID]] = {}
    for device, serving in connection.execute(OWNER_ORGS, names).fetchall():
        found.setdefault(str(device), []).append(UUID(str(serving)))
    return found


def _served(connection: Connection, facts: Facts, org: UUID) -> frozenset[UUID]:
    """The subscriptions the organization has for a session on the device, by the reads and the two conditions of its
    pool (`_shared`), for either agent program: the records that verify by the hub's verdict and that the device may
    open, logged-out ones included. One without such a record serves nothing. The access kind the task is pinned to
    is not asked, for either program: the hosted orchestrator runs on the organization's subscriptions (`pooled`), and
    on its owner's own access only where no organization serves it. The session's device opens the record for the same
    organizations (`agent_runner.model.ordered._served_opened`): an active user membership of the owner is enough, for
    either program."""
    program = _program(facts)
    scope = Scope(
        facts.session,
        org,
        facts.device,
        facts.platform,
        None,
        facts.now,
        shared=None if facts.verified is None else facts.verified.shared,
        program=None if program is None else program.family,
        takes_further=facts.takes_further,
        takes_lent=facts.takes_lent,
        store=facts.verified is None or facts.verified.store,
    )
    reads = _kept_reads(connection, scope)
    opened = _opened_owners(connection, scope, reads)
    judged = zip(reads.releases, reads.verdicts, strict=True)
    return frozenset(
        release.id for release, verdict in judged if verdict == summary.VERIFIED and release.owner in opened
    )


def pool_org(connection: Connection, facts: Facts) -> UUID | None:
    """The organization whose subscriptions serve the hosted orchestrator (ADR-320; moved from
    `agent_runner.model.hosted.pool_org_of`): for a main session whose effective rights profile is the built-in
    `orchestrator` (the name the hub gives only to the tasks it created as hosted orchestrators and locks there,
    ADR-320 section 3; since ADR-912 with its read-only lookups) in the private organization of its owner, the first
    organization by ID the owner is an active user member of, in which the device acts (`orchestrator_orgs`) and that
    has a subscription for it (`_served`: a verified one the device may open) that holds a login; only while none has
    one the first with a logged-out one, so the session waits for a login. None for every other session. The placement
    asks the same of every candidate device (`agent_hub.scheduler.reach`), and so does the choice of the program
    (`agent_hub.agents.hosted_choice`). Of several organizations the logins of the first one with a
    subscription are read in one statement, those of all others, only when it has none, in one more."""
    if facts.depth != 0:
        return None
    profile = effective(connection, facts.session)
    if profile is None or profile.name != ORCHESTRATOR:
        return None
    serving = orchestrator_orgs(connection, facts.org, facts.owner, [facts.device]).get(str(facts.device), [])
    held = ((org, records) for org in serving if (records := _served(connection, facts, org)))
    first = next(held, None)
    if first is None:
        return None
    if len(serving) == 1 or _logins(connection, facts, first[1]):
        return first[0]
    rest = list(held)
    logins = _logins(connection, facts, frozenset[UUID]().union(*(records for _org, records in rest)))
    return next((org for org, records in rest if records & logins), first[0])


def _logins(connection: Connection, facts: Facts, records: frozenset[UUID]) -> set[UUID]:
    """Those of `records` that hold a login (`records.with_login`), read once per pass; no statement without one."""
    kept = None if facts.verified is None else facts.verified.shared
    key = ("logins", tuple(sorted(str(record) for record in records)))
    found: set[UUID] = _kept({} if kept is None else kept, key, lambda: with_login(connection, records))
    return found


def admin_served(connection: Connection, facts: Facts) -> tuple[UUID, ...]:
    """The organizations whose subscriptions serve a session of an admin's private organization besides its own
    (ADR-1907): the one rule `agent_hub.subscriptions.shared.admin_orgs` for the session's organization and owner,
    while the switch `admin_private_accesses` is on (`Facts.admin_on`) - read from the membership rows at every
    decision, so a lost admin role ends it for the next one - and only the organizations the session's device acts in
    with an assigned workgroup while its runner, and for a device of the central relay every executor of it, announced
    that it admits such an order (`shared.ON_DEVICE`, `ASSIGNED`, `RELAY_ADMITS`, ADR-1907 sections 2 and 4). Empty
    for every other session (one statement, none while the switch is off). The session's own organization stays the
    one whose decision it is (`access_decision.org_id`), whose DFX access (`platform_step`) and credit hold. Empty as
    well while the volume bound withholds the private organization (`shared.withheld`, one statement more only when the
    rule names an organization; in a pass of `decide_again` once per private organization, `Pass.shared`).
    The sessions of a withheld organization get only its own accesses, as while the switch is off."""
    kept = None if facts.verified is None else facts.verified.shared
    found = shared_rule.admin_orgs(
        connection, facts.org, facts.owner, on=facts.admin_on, device=facts.device, kept=kept
    )
    return tuple(UUID(org) for org in found)


@dataclass
class Reader:
    """The accesses of a session's steps as the hub knows them, read when the walk asks; `org` is the organization
    whose subscriptions serve it, `keep` the subscription the session runs on and keeps while it stays eligible
    (`waits`: it waits on that one, `Scope.waits`), `candidates` those of the step of the organization's
    subscriptions once it was asked."""

    connection: Connection
    facts: Facts
    catalog: ModelCatalog
    org: UUID
    keep: str | None = None
    waits: bool = False
    candidates: list[Candidate] = field(default_factory=list)
    seen: dict[str, Step] = field(default_factory=dict)
    """The access of each step the walk asked, read once per decision."""
    locked: bool = True
    """The step of the organization's subscriptions is read under the advisory locks (`pool`)."""
    gateway: str | None = None
    """The upstream of the gateway a running child session holds (`GATEWAY`, `_gateway`), None for every other
    session: a step of another upstream does not serve it, because its runner could not carry such an order out -
    nothing suspends and resumes a child. With nothing free on its upstream it waits for the earliest release there
    (`order_of`), and fails only without any."""
    admin: tuple[UUID, ...] = ()
    """The organizations an admin's private organization is served for besides `org` (`admin_served`, ADR-1907)."""
    on_marked: bool = False
    """The session runs on the owner's marked record: its current order is an own one that names no record."""
    duplicate: bool = False
    """The marked record is an account that already is a subscription of an organization of the owner, and the session's
    device opens that one (`opening.opened_on`): it serves from there alone, and the owner's other own records as
    before."""
    marked: Step | None = None
    """What the decision read of the marked record while the owner has further records of the own sessions."""
    mine: list[Candidate] = field(default_factory=list)
    """The candidates among those further records, once their step was asked."""
    reads: dict[Any, Any] = field(default_factory=dict, repr=False)
    """What a decision outside a pass read of the owner's records, so it reads them once (`_kept`)."""
    placing: bool = False
    """The locks of the placements were taken to count the sessions of the marked record (`_weighed`)."""

    def owned(self) -> frozenset[str]:
        """The keys of the further records the owner uses for the own sessions (`shared.own_used`), of the program of
        the session, on a device that takes them (`Facts.takes_own`); none on any other."""
        facts, program = self.facts, _program(self.facts)
        if not facts.takes_own:
            return frozenset()
        kind = record_kind("subscription", None if program is None else program.family)
        return frozenset(str(release.id) for release in _own_used(self.connection, facts.owner, kind, self._kept()))

    def _kept(self) -> dict[Any, Any]:
        """The reads the pass of `decide_again` keeps (`Pass.shared`), else those of this decision (`reads`)."""
        shared = None if self.facts.verified is None else self.facts.verified.shared
        return self.reads if shared is None else shared

    def label(self, source: str | None, key: str | None, kind: str | None) -> str | None:
        """The access label of an order `kind`, `source`, `key` of this session (`subscription`, `api_key`, `operator`,
        `platform`), None without an access. A record of the owner's own sessions is the own subscription, whatever form
        its order has."""
        if source == SHARED and key in self.owned():
            return kind
        return OPERATOR if source in (SHARED, FILE) else kind

    def compared(self) -> bool:
        """Several subscriptions were compared, which takes the locks of `pool`."""
        return self.placing or (self.locked and (OPERATOR in self.seen or bool(self.mine)))

    def listed(self) -> list[Candidate]:
        """The candidates of both steps that were asked, each record once."""
        known = {candidate.key for candidate in self.mine}
        return [*self.mine, *(candidate for candidate in self.candidates if candidate.key not in known)]

    def serves(self, step: str) -> bool:
        """The step can serve the session: its access kind is of the provider family the session is bound to
        (`Facts.family`, ADR-791) and of the upstream a running child's gateway holds (`gateway`), and the catalog
        allows the session's model for it - always, unless the model is required. The catalog names no model of the
        second program's family, and none bars its steps: a session of it runs the model the family's table holds, else
        the family's default (`programs.session_model`), whatever model a setting named."""
        kind, family = KIND_OF[step], self.facts.family
        if family is not None and family_of(step, family) != family:
            return False
        if self.gateway is not None and GATEWAY[kind] != self.gateway:
            return False
        if _program(self.facts) is not None:
            return True
        return not self.facts.required or self.facts.model in self.catalog.allowed[kind]

    def model(self) -> str | None:
        """The model the session runs on a subscription: the model it prefers when the catalog allows it there, else the
        subscription's default (None). For the second program it is the model the hub sends to the device, which is
        always named (`Facts.model`): the family's default is no None, so a refusal of it matches."""
        model, program = self.facts.model, _program(self.facts)
        if program is not None:
            return model
        return model if model is not None and model in self.catalog.allowed["subscription"] else None

    def look(self, step: str) -> Step:
        if step not in self.seen:
            self.seen[step] = self._read(step)
        return self.seen[step]

    def ended(self, step: str) -> bool:
        """An access whose record the walk reads in no step bars the paid DFX access `step` without the crossing
        (`walk`): an own subscription of either agent program its owner logged out of (`logged_out`). Judged at every
        decision, so no later write - an API key deleted, a logout - opens DFX access. Only a walk that passes the
        subscriptions on its way to DFX access asks, so only one without a pin, and only where there is such an access:
        an owner who prefers DFX access and a session bound to its family keep it."""
        facts = self.facts
        if step != "platform" or facts.settings.crossing or "subscription" not in plan(facts.preference, facts.family):
            return False
        if self.look(step).state == MISSING:
            return False
        return logged_out(self.connection, facts.owner, None if facts.verified is None else facts.verified.shared)

    def _read(self, step: str) -> Step:
        if step == "subscription" and self.owned():
            duplicate = self.duplicate
            self.marked = Step(MISSING) if duplicate else own_step(self.connection, self.facts, step, self.model())
            scope = replace(self._scope(), own=self.facts.owner, admin=(), shared=self._kept())
            further, self.mine = further_own(self.connection, scope, locked=self.locked)
            self.marked = self._weighed(self.marked, compared=further.state == FREE)
            kept = None if self.waits else self.keep
            return best_own(self.marked, further, keep=kept, on_marked=self.on_marked and not self.waits)
        if step in OWN_STEPS:
            found = own_step(self.connection, self.facts, step, self.model())
            return self._weighed(found) if step == "subscription" else found
        if step == "platform":
            return platform_step(self.connection, self.facts)
        found, self.candidates = pool(self.connection, self._scope(), locked=self.locked)
        return found

    def _weighed(self, marked: Step, *, compared: bool = False) -> Step:
        """The owner's marked subscription with the value the choice compares (`share`, `own_used`), as the others
        have theirs. Its sessions are counted only when that decides something: it is free, the session does not
        run on it already, and another own one (`compared`) or the organization's (`_competes`) competes with it."""
        facts = self.facts
        if marked.state != FREE or marked.free is None or (self.on_marked and not self.waits):
            return marked
        if not compared and not _competes(facts.preference, facts.settings, self.serves, family=facts.family):
            return marked
        if self.locked:
            # before the count: what another decision places meanwhile is counted (`pool` takes the same locks later)
            lock_placements(self.connection, None if facts.verified is None else facts.verified.shared)
            self.placing = True
        placements = own_used(self.connection, facts)
        return replace(marked, rank=share(marked.free, placements), placements=placements)

    def _scope(self) -> Scope:
        """Whose candidates the step of the organization's subscriptions asks."""
        facts, model, program = self.facts, self.model(), _program(self.facts)
        family = None if model is None else quotas.model_family(model)
        return Scope(
            facts.session,
            self.org,
            facts.device,
            facts.platform,
            family,
            facts.now,
            model,
            self.keep,
            self.waits,
            facts.waiting,
            shared=None if facts.verified is None else facts.verified.shared,
            piece=_piece(facts.verified, facts.session, facts.now),
            admin=self.admin,
            program=None if program is None else program.family,
            takes_further=facts.takes_further,
            takes_lent=facts.takes_lent,
            owned=self.owned(),
            # a pin walks one access kind, a hosted orchestrator an organization serves only that one's (`pooled`)
            unpaid=facts.pinned is not None or self.org != facts.org,
        )

    def logged(self, order: Order) -> list[Candidate]:
        """The candidates the decision log keeps (`record`): those of the organization's subscriptions, and first the
        owner's own subscription as the candidate `own` - excluded with its reason (`blocked` or `token`) while the
        walk read it refused (`REFUSED`), or eligible with its figures when it competed with the
        organization's subscriptions and lost: it was free, its catalog serves the session, the pool was read, and
        the order names a subscription of the organization (`_higher_pool`). Never while the order is on the own
        subscription itself - the candidates are the other subscriptions -, nor when the crossing rules kept the pool
        out or its catalog does not serve the model: then nothing was compared. So the log and `GET
        /v1/sessions/{session}` say why it was skipped (`agent_hub.models.explain`). Never a record ID, an owner or a
        token. The owner's further records of the own sessions are candidates by their IDs (`mine`), like the
        organization's, whichever of them the order names."""
        own = self.seen.get("subscription") if self.marked is None else self.marked
        if own is not None and own.state == REFUSED:
            return [Candidate(OWN_CANDIDATE, OWN_CANDIDATE, own.why or BLOCKED), *self.listed()]
        asked = OPERATOR in self.seen or bool(self.mine)
        compared = asked and order.source in (SHARED, FILE) and self.serves("subscription")
        if own is not None and own.state == FREE and compared:
            listed = Candidate(OWN_CANDIDATE, OWN_CANDIDATE, None, own.free, own.measured_at, own.placements)
            return [listed, *self.listed()]
        return self.listed()

    def former(self, current: Sequence[Any] | None) -> moves.Former | None:
        """What the session ran on by its current order (`CURRENT`) and why a new order leaves it
        (`agent_hub.models.moves`), None without an order a runner carried out: by the access of its step as this
        decision read it - a step the walk did not reach is free for the session (an access before it in the order of
        the kinds serves it now, or the owner's preference no longer names it), and a step whose catalog does not
        allow a required model cannot be used, and neither can one whose family the task's production logs bar
        (`_logs_bar`). A session that fails whatever is free (`Facts.unavailable`: `_fixed` decides before any step is
        read - `feature_off`, where the pin itself is not read, or a session the further program cannot run yet) leaves
        every access as `unusable`, never `released`: the new order gives none."""
        if current is None or current[0] is None or not current[4]:
            return None
        kind, source, key = current[0], current[1], current[2]
        label = self.label(source, key, kind)
        assert label is not None  # the order names an access
        if self.facts.unavailable is not None:
            return moves.Former(label, moves.UNUSABLE)
        logs = _program(self.facts) is not None and _logs_bar(self.facts)
        if logs or not self.serves(label):
            # the catalog of the former access does not allow the model the session must run now, or the walk left it
            # out
            return moves.Former(label, moves.UNUSABLE)
        if source not in (SHARED, FILE):
            step = self.seen.get(kind, Step(FREE))
            # the time of the next try of an access used up for an unknown time is no release (`Step.probe`)
            why, until = STEP_WHY.get(step.state, moves.UNUSABLE), None if step.probe else step.until
            if step.state == USED_UP and step.why == REFUSES_MODEL:
                # an own subscription that refuses the session's model: the same reason as the organization's
                why = moves.MODEL
        else:
            found = next((item for item in self.listed() if item.key == key), None)
            kind, until = label, None if found is None else found.until
            reason = None if found is None else found.reason
            why = moves.RELEASED if reason is None else REASON_WHY.get(reason, moves.UNUSABLE)
        # only a used-up access names its release
        return moves.Former(kind, why, until if why == moves.EXHAUSTED else None)

    def refusing(self, order: Order) -> str | None:
        """The access label of the access an order waits on while that access refuses the session's model, as this
        decision read it (`REFUSES_MODEL`: the candidate of the organization's subscription the order names, or the
        owner's own subscription used up only by its refusal, `Step.why`); None for an order that does not wait, or
        waits for another reason. The reason of a first wait, which has no former order to carry it (`_first_wait`)."""
        label = self.label(order.source, order.key, order.kind)
        if label is None or order.wait_until is None:
            return None
        if order.source in (SHARED, FILE):
            found = next((item for item in self.listed() if item.key == order.key), None)
            return label if found is not None and found.reason == REFUSES_MODEL else None
        step = self.seen.get(label)
        return label if step is not None and step.state == USED_UP and step.why == REFUSES_MODEL else None


# --- the decision ---

RECORD = (
    "INSERT INTO hub.session_access AS a (session_id, seq, kind, source, key, wait, cause, applied, decided_at,"
    " placed_at) VALUES (%(session)s, 1, %(kind)s, %(source)s, %(key)s, %(wait)s, %(cause)s, %(applied)s, %(at)s,"
    " %(placed)s)"
    " ON CONFLICT (session_id) DO UPDATE SET seq = a.seq + 1, kind = EXCLUDED.kind, source = EXCLUDED.source,"
    " key = EXCLUDED.key, wait = EXCLUDED.wait, cause = CASE WHEN EXCLUDED.cause ->> 'since' IS NOT NULL"
    " AND a.cause ->> 'since' IS NOT NULL AND a.cause ->> 'reason' = EXCLUDED.cause ->> 'reason'"
    " THEN EXCLUDED.cause || jsonb_build_object('since', a.cause -> 'since') ELSE EXCLUDED.cause END,"
    " applied = EXCLUDED.applied, decided_at = EXCLUDED.decided_at,"
    " placed_at = CASE WHEN a.applied AND a.key IS NOT DISTINCT FROM EXCLUDED.key"
    " THEN COALESCE(a.placed_at, a.decided_at) ELSE EXCLUDED.placed_at END,"
    " crossed = a.crossed AND a.key IS NOT DISTINCT FROM EXCLUDED.key RETURNING a.seq"
)
"""The upsert of a session's current order. `placed_at` (since when the session is on the subscription the order
names) is kept while a runner carried the former order out and the subscription stays the same: a new order for it is no
new placement. The time of an order no runner carried out is no placement time: the new one brings its own (`record`,
`since`). The mark `crossed` of a running session (`CROSSED_AT`) stays as long as its order names the same
subscription. The beginning of a subagent's wait without an access (`SINCE`) is kept while each new order is such a wait
for the same reason."""
LOGGED = (
    "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
    " reason, candidates, applied, decided_at) VALUES (%(id)s, %(session)s, %(seq)s, %(org)s, %(device)s,"
    " %(trigger)s, %(kind)s, %(source)s, %(key)s, %(wait)s, %(reason)s, %(candidates)s, %(applied)s, %(at)s)"
)


def _text(candidate: Candidate) -> str:
    """A candidate in the log line: `<key>=<free>`, or the two figures the choice compares when other sessions count
    for it (`<key>=<free>/<sessions with this one>`), `<key>=unread` (no figure) or `<key>=<reason>`."""
    free, others = candidate.free, candidate.placements
    shown = "unread" if free is None else f"{free:.1f}" + (f"/{1 + others}" if others else "")
    return f"{candidate.key}={candidate.reason or shown}"


def applies(facts: Facts, order: Order) -> bool:
    """The order is a placement that counts for the later choices: the runner of the session's device carries it out
    (`Facts.obeys`) and it names an access (ADR-818 section 7)."""
    return facts.obeys and order.kind is not None


def unserved(facts: Facts, order: Order) -> bool:
    """The order keeps a subagent waiting without an access (`_walked`, `order_of`)."""
    return facts.depth > 0 and order.kind is None and order.wait_until is not None


POOL = "pool_org"
"""The key of `hub.session_access.cause` that names the organization whose subscriptions serve the hosted orchestrator
(`agent_hub.sessions.rows` tells it as `serving_org_id` of a task that failed for want of an access)."""
SINCE = "since"
"""The key of `hub.session_access.cause` with the beginning of a subagent's wait without an access (ADR-4686): the time
of the first order that named none for its reason, which the renewals of the order do not move (`RECORD`)."""


def cause_of(trigger: str, order: Order, former: moves.Former | None, pool: UUID | None = None) -> dict[str, Any]:
    """`cause` of an order (ADR-818 section 5): the trigger, the reason of an order without an access, and - for a
    session that ran on an access before - `former`: that access, why the session leaves it and until when it is
    used up, the fields the runner renders the continuation sentence from (ADR-081 section 5). `pool`: the organization
    whose subscriptions serve the hosted orchestrator (`pool_org`), kept for the hub's own task row (`POOL`)."""
    cause: dict[str, Any] = {"trigger": trigger, "reason": order.reason}
    if order.detail is not None:
        cause["detail"] = order.detail
    if former is not None:
        cause["former"] = former.as_json()
    if pool is not None:
        cause[POOL] = str(pool)
    return cause


CROSSES = (
    "SELECT COALESCE(u.fallback_own_to_dfx, false) OR t.model_consent FROM hub.task t"
    " LEFT JOIN hub.user_settings u ON u.user_id = %s WHERE t.id = %s"
)


def crosses(connection: Connection, owner: UUID, task: UUID) -> bool:
    """`Settings.crossing` of a session of `owner` in `task` before there is one: the reviewer's access is judged at its
    request (`agent_hub.agents.review_child._access`)."""
    row = connection.execute(CROSSES, (owner, task)).fetchone()
    return bool(row is not None and row[0])


def _further(facts: Facts) -> bool:
    """The session is pinned to the family of a further program (ADR-1027): its orders on the organization's
    subscriptions name a record of that family (`shared` with the record's ID)."""
    return facts.pinned is not None and facts.pinned.further


def _program(facts: Facts) -> combinations.Combination | None:
    """The combination of a session of the second agent program, None for one of the first program and for a relayed
    family (`_fixed`). The walk is the same for both programs (module docstring); this names the family whose records
    and limit keys its steps read (`own_step`, `_program_reads`)."""
    pinned = facts.pinned
    return pinned if pinned is not None and pinned.further and not pinned.relayed else None


def record(
    connection: Connection,
    facts: Facts,
    order: Order,
    found: Sequence[Candidate],
    *,
    trigger: str,
    former: moves.Former | None = None,
    since: datetime | None = None,
    pool: UUID | None = None,
) -> int:
    """Keep the order as the session's current one, append the decision with its candidates to the log and write the
    log line `access.chosen`; the order's `seq`. An order without a kind, or for a runner that does not obey the
    orders, is never a placement (`applies`). `since`: since when the session is on the ordered subscription when
    that is earlier than this order (a session adopted from a runner that chose itself); a subscription the session
    was ordered onto before keeps its time anyway (`RECORD`). `pool`: `cause_of`."""
    wait = order.wait()
    cause = cause_of(trigger, order, former, pool)
    if unserved(facts, order):
        cause[SINCE] = format_time(facts.now)
    values = {
        "session": facts.session,
        "org": facts.org,
        "device": facts.device,
        "trigger": trigger,
        "kind": order.kind,
        "source": order.source,
        "key": order.key,
        "wait": None if wait is None else Jsonb(wait),
        "cause": Jsonb(cause),
        "reason": order.reason,
        "candidates": Jsonb(log_of(found, order.key, order.source, wait is not None)),
        "applied": applies(facts, order),
        "at": facts.now,
        "placed": since or facts.now,
    }
    row = connection.execute(RECORD, values).fetchone()
    assert row is not None  # the upsert returns its row
    seq = int(row[0])
    logged = {**values, "id": uuid7(int(facts.now.timestamp() * 1000)), "seq": seq}
    connection.execute(LOGGED, logged)
    LOG.info(
        "access.chosen session=%s device=%s trigger=%s seq=%d kind=%s source=%s key=%s wait=%s reason=%s applied=%s"
        " candidates=%s",
        facts.session,
        facts.device,
        trigger,
        seq,
        order.kind or "-",
        order.source or "-",
        order.key or "-",
        "-" if order.wait_until is None else format_time(order.wait_until),
        order.reason or "-",
        "yes" if values["applied"] else "no",
        ",".join(_text(candidate) for candidate in found) or "-",
    )
    return seq


BIND = "UPDATE hub.session SET bound_family = %s, bound_model_id = %s WHERE id = %s AND bound_family IS NULL"


def bound_model(facts: Facts, kind: str, catalog: ModelCatalog) -> str | None:
    """The model a session is bound to with its first order of the access kind `kind`: the model of the binding it
    takes over (`Facts.family`: the session it continues, or its parent - `Facts.model` is that binding's model);
    else the model it runs there - the model the decision was made for when the catalog allows it for the kind, else
    the default of the kind (the platform default for DFX access; none for a subscription or an API key, where the
    agent's own default runs)."""
    if facts.family is not None or (facts.model is not None and facts.model in catalog.allowed[kind]):
        return facts.model
    return catalog.platform_default if kind == "platform" else None


def bind(connection: Connection, facts: Facts, order: Order, catalog: ModelCatalog) -> None:
    """Bind the session with its order (ADR-791; ADR-818 section 11: the hub sets the binding with its decision,
    where the runner set it at its first resolution before): the first order with an access that the runner of the
    device carries out (`applies`) binds the session to the provider family of that access - the family of the
    binding it takes over, which the walk kept it in - and to its model (`bound_model`), for its whole lifetime. A
    bound session, an order without an access and an order for a runner that chooses itself bind nothing: such a
    runner's first transition that reports a model access does (`agent_hub.sessions.transitions.record`)."""
    if facts.bound or not applies(facts, order):
        return
    if facts.pinned is not None and facts.pinned.further:
        # ADR-1027: the order of `openai`/`google` is no Claude access - the task's pin is the session's binding
        # (`Facts.family`; the relay lists it with the pinned family, `agent_hub.central.relay.listed`)
        return
    assert order.kind is not None  # an order that applies names an access
    connection.execute(BIND, (FAMILIES[order.kind], bound_model(facts, order.kind, catalog), facts.session))


def decide(
    connection: Connection,
    session_id: UUID | str,
    now: datetime,
    *,
    trigger: str,
    catalog: ModelCatalog,
    root_key: bytes,
    again: bool = False,
    adopting: bool = False,
    effects: Effects | None = None,
    notices: list[Notification] | None = None,
    verified: Verified | None = None,
    raised_from: str | None = None,
    after_answer: bool = False,
    placing: TaskRow | None = None,
) -> Order | None:
    """Decide and record the model access of a session placed on a device (module docstring); None for a session
    that is not placed. The order counts as a placement when the runner of the device carries it out (`applies`).
    `raised_from`: the decision is made for a raise of the task's urgency from this urgency (`urgency.Subject`).
    `after_answer`: the decision runs after every answer - the periodic review, the jobs and the notification worker
    - and the rule of the hold by urgency begins and ends holds there. Without it (the default: every request and
    every device call, and whatever caller does not name the mode) the rule only reads (`_judge` with `defer`): a hold
    that would begin or end is left for the decision after the answer, for which the signal `urgency.changed` of the
    session's task is recorded on `effects` (`agent_hub.urgency.signals.after_answer`, sent after the caller's
    commit), so a request writes no row, audit or frame of the rule (ADR-1148 section 4 point 4, rule E-87).
    `adopting` (with `again`): the session's runner chose its access itself until now (`adopt`) - what the session
    keeps is the access it actually runs on (`_running`), not an order no runner carried out.
    `again`: the hub decides again for a session that has an order (ADR-818 section 6) - the session keeps the
    subscription it runs on while that stays eligible, the decision is recorded only when the order differs from the
    current one (or counts as a placement now and did not before), and a recorded one is announced to the device
    with the hint `reconcile {}` on `effects`. With a recorded order the hub writes what follows from it for a runner
    that obeys (`_written`: the wait of the session and the audit `session.model_switched`); the notification rows
    of a switch go to `notices`, which the caller publishes after its commit. A decision made again locks the task
    row first with `lock_task`, which takes the global audit lock right before the row - the one order of every writer
    of a task and its sessions (`agent_hub.sessions.taskstate`): the audit lock, the task rows, the session rows, the
    audit rows; the decision's own lock of the audit chain is then taken again without waiting.
    `placing`: the task row the placement of the session locked (`agent_hub.sessions.lifecycle.place`), which derives
    the task itself after the decision; with it a first order that waits on an access refusing the session's model
    writes the task's event of that reason (`_first_wait`)."""
    facts = facts_of(connection, session_id, now, root_key, verified)
    if facts is None:
        return None
    task = lock_task(connection, facts.task) if again and facts.task is not None else None
    current = connection.execute(CURRENT, (facts.session,)).fetchone() if again else None
    judged = _judge(
        connection, facts, catalog, current, adopting=adopting, raised_from=raised_from, defer=not after_answer
    )
    if judged.deferred and effects is not None:
        from agent_hub.urgency.signals import after_answer as later  # noqa: PLC0415 - the worker imports this module

        assert facts.task is not None  # `SESSION` joins the task
        later(effects, facts.task)
    order, reader = judged.order, judged.reader
    found: list[Notification] = []
    if judged.changed:
        former = reader.former(current)
        if order.kind in ("subscription", "api_key") and not reader.compared():
            # nothing was compared for this order, so no lock is held yet: the next choice waits for it and counts it,
            # that of a new task between own API keys as well (`agents.choice`)
            lock_placements(connection, None if facts.verified is None else facts.verified.shared)
        record(
            connection,
            facts,
            order,
            reader.logged(order),
            trigger=trigger,
            former=former,
            since=judged.since,
            pool=judged.pool,
        )
        bind(connection, facts, order, catalog)
        # the hold before the wait: the derivation of the task that `_written` runs reads the hold as it is now
        _held(connection, task, judged)
        held = judged.verdict is not None and judged.verdict.differs
        # what a subagent waits for decides its task's record too (`agent_hub.attention.store`, ADR-4686)
        held = held or (facts.depth > 0 and current is not None and None in (order.kind, current[0]))
        label = reader.label(order.source, order.key, order.kind)
        found = _written(
            connection, facts, order, former, label=label, catalog=catalog, task=task, effects=effects, held=held
        )
        if task is not None and facts.obeys and order.reason == UNAVAILABLE and unserved(facts, order):
            # its main session may go on working, and then no record of the task tells the owner
            found += rules.access_rule(connection, task.id, facts.now)
        if former is None and current is None and placing is not None:
            found += _first_wait(connection, facts, order, reader.refusing(order), catalog=catalog, task=placing)
    # also for an order that stays as it is, when a decision is made for it all the same; a waiting order the periodic
    # job does not decide again is covered by its own check per organization (`agent_hub.models.occasions.outage`);
    # either way the notice of an outage is written once (`rules._TOLD`). The platform state is the pass's
    # (`Facts.verified`), read once for every decision of the pass.
    found += _outage(connection, facts, order, reader, facts.verified or _pass(verified, root_key))
    if notices is not None:
        notices.extend(found)
    elif effects is not None:
        # a caller without a list of its own (a placement, a child, a runner that starts to obey): the rows go out
        # after its commit through the notification worker (`agent_hub.notifications.signals.on_written`)
        for written in found:
            effects.signal(rules.WRITTEN, notification_id=written.id)
    if judged.holds:
        assert current is not None  # only a current order holds
        return Order(current[0], current[1], current[2])
    if judged.changed and again and effects is not None:
        effects.hint(facts.device, RECONCILE_HINT, {})
        if facts.depth > 0 and current is not None and None in (order.kind, current[0]):
            child_wait.tell_parent(connection, facts.session, effects)  # its parent reads what it waits for (ADR-4686)
    return order


@dataclass(frozen=True)
class Outage:
    """Every subscription of an organization is used up as a whole (`org_outage`): `until` the earliest release
    among them when every one has a known release, None when one of them has none."""

    until: datetime | None


def org_outage(connection: Connection, org: UUID, now: datetime, platform: PlatformState | None) -> Outage | None:
    """The state of an organization's subscriptions of every agent program as a whole, whatever any session runs or
    asks: an outage when it has at least one subscription - a subscription of either program the one rule releases for
    it, which the hub's verdict verifies (`candidate_rows.read`) - and every one of them is used up by a window of the
    whole subscription (`quotas.whole_used_up`) or exhausted or blocked by a limit the hub keeps (`limits.state`).
    A deferral, a record on probation, a refused model, a refusal of a runner and a week per model are no outage; None
    without one.

    A subscription counts while sessions of the organization can run on it (`shared.startable`): one of a further
    program that is not the organization's primary record while a device of the organization opens it, one of either
    program that the operator's pool alone releases while the organization has a platform device. One of a further
    program counts only while the switch `multi_agent` is on. The limits of the primary one are kept under the family's
    key of the organization as well (`limits.states_of`), as the decision joins them (`_program_reads`)."""
    ends: list[datetime | None] = []
    settings = bound.access()
    # the subscriptions, verdicts and readings from the organization's prepared candidate list (ADR-1963)
    prepared = candidate_rows.read(connection, org, platform, now, None if settings is None else settings.verdict_key)
    releases = list(prepared.releases)
    verdicts = {release.id: verdict for release, verdict in zip(releases, prepared.verdicts, strict=True)}
    keys = {str(record): [str(record)] for record in verdicts}
    if settings is not None and settings.features.enabled(MULTI_AGENT):
        for held in prepared.programs:
            releases.append(held.release)
            verdicts[held.id] = held.verdict
            family = [limits.own_key(org, held.family)] if held.primary else []
            keys[str(held.id)] = [str(held.id), *family]
    startable = {release.id for release in shared_rule.startable(connection, org, releases)}
    states = limits.states_of(connection, keys, now)
    for record, verdict in verdicts.items():
        if verdict != summary.VERIFIED or record not in startable:
            continue
        reading = prepared.readings.get(record)
        used, until = quotas.whole_used_up([] if reading is None else reading["windows"], now)
        limit = states.get(str(record))
        if limit is not None and limit.kind in (limits.EXHAUSTED, limits.BLOCKED):
            # the later of both releases; unknown when either is
            unknown = limit.kind == limits.BLOCKED or limit.until is None or (used and until is None)
            until = None if unknown else max(until or now, limit.until or now)
            used = True
        if not used:
            return None
        ends.append(until)
    if not ends:
        return None
    known = [end for end in ends if end is not None]
    return Outage(min(known) if len(known) == len(ends) else None)


def _outage(
    connection: Connection, facts: Facts, order: Order, reader: Reader, platform: Verified
) -> list[Notification]:
    """The notice to the admins of the organization whose subscriptions serve the session (`Reader.org`) that none
    of them, of any agent program, is usable (`rules.no_access_rule`): for an order that waits while the organization's
    subscriptions as a whole are in an outage (`org_outage`) - decided from the organization's state alone, never from
    what one session runs, asks or may use, so neither a deferral nor a model, a family or a device of one session makes
    one. The notice names the earliest true release, none when one of the subscriptions has no known release. An order
    held by the rule of the hold by urgency (`urgency.REASON`) waits with an access the walk gave it, so its
    organization is in no outage (a used-up organization gives a quota wait, which ends the hold): it is never asked,
    also not for every held session of a pass (ADR-1148 section 4 point 1)."""
    if order.wait_until is None or order.reason == urgency.REASON:
        return []
    # the organization's state needs the verified platform state also for a session on a device of the organization
    found = org_outage(connection, reader.org, facts.now, facts.platform or platform(connection))
    return [] if found is None else rules.no_access_rule(connection, reader.org, found.until, facts.now)


@dataclass(frozen=True)
class Judged:
    """What a decision found: the order, the reader it was read with, since when an adopted session runs on its
    access, whether the current order holds as it is (`_holds`) and whether the order differs from the current
    one - then it is recorded."""

    order: Order
    reader: Reader
    since: datetime | None
    holds: bool
    changed: bool
    subject: urgency.Subject | None = None
    """The session as the rule of the hold by urgency judged it (None for an order that holds as it is)."""
    verdict: urgency.Verdict | None = None
    """The rule's verdict (`urgency.rule.judge`): `differs` when a hold begins or ends with this order."""
    deferred: bool = False
    """A hold would begin or end, and the pass left it for the decision after the answer (`_judge` with `defer`)."""
    pool: UUID | None = None
    """The organization whose subscriptions serve the hosted orchestrator (`pool_org`)."""


def _held(connection: Connection, task: TaskRow | None, judged: Judged) -> None:
    """Write the hold by urgency that begins or ends with the recorded order (ADR-1148 section 6 point 4), in the
    transaction that records it and under the task's row lock: the row the decision made again locked (`task`), else
    - a placement - the row its caller holds already (`agent_hub.sessions.lifecycle`: every caller of `place` holds
    the task row or has just created it, after the global audit lock), which `lock_task` takes again without waiting,
    together with the audit lock it holds already - so nothing here waits for a lock in another order than the one of
    `agent_hub.sessions.taskstate`. The hold writes only rows of its session (`urgency.store.record`), never the
    organization's stored figure."""
    if judged.verdict is None or judged.subject is None or not judged.verdict.differs:
        return
    held = task or lock_task(connection, judged.subject.task)
    assert held is not None  # the session's task exists (`SESSION` joins it)
    urgency_store.record(connection, held, judged.subject, judged.verdict)


def _orchestrator(connection: Connection, facts: Facts) -> bool:
    """The session's effective rights profile is the built-in `orchestrator`, the hosted orchestrator's (ADR-320) -
    also while no organization's subscriptions serve it (`pool_org` None). Asked for a session of any depth: the rule
    never holds a subagent anyway."""
    profile = effective(connection, facts.session)
    return profile is not None and profile.name == ORCHESTRATOR


def _open_pull(connection: Connection, subject: urgency.Subject) -> bool:
    """The session's task works on an open pull request waiting for no person while the switch `open_pull_guard` is
    on (ADR-1517, "Never paused"): the rule never holds it. Asked only for a session the rule would otherwise hold."""
    from agent_hub.openpulls.store import works_on_open_pull  # noqa: PLC0415 - the guard imports the sessions area

    known = bound.access()
    if known is None or not known.features.enabled(OPEN_PULL_GUARD):
        return False
    return works_on_open_pull(connection, subject.task)


HOLDER = "SELECT owner_id FROM hub.credential WHERE id = %s AND owner_id = ANY(%s)"
"""The organization among some that holds a record (`figure_org`)."""


def figure_org(connection: Connection, facts: Facts, reader: Reader, order: Order) -> UUID:
    """The organization whose figure "net free" the rule of the hold by urgency judges the session by (ADR-1148
    section 1): the organization whose subscriptions serve it (`Reader.org`) - and for a session of an admin's private
    organization (`Reader.admin`, ADR-1907) whose order names a subscription of an organization it is served for, that
    organization, so the session is held and released by the same figure as a session of that organization on the same
    subscription. A record released for the session's own organization stays its own; else the first of the
    organizations it is served for that releases the record (by ID); a record none of them releases any more - a
    release withdrawn and committed between the walk and this read - is the session's own. A further program's
    subscription an organization holds is judged by that one (`HOLDER`), its release. Without `Reader.admin` (every
    other session, and every session while the switch `admin_private_accesses` is off) nothing is read."""
    if not reader.admin or order.key is None or order.source != SHARED:
        return reader.org
    served = [reader.org, *reader.admin]
    program, kinds = _program(facts), walk_kinds()
    if program is not None:
        holder = connection.execute(HOLDER, (order.key, served)).fetchone()
        if holder is not None:
            return UUID(str(holder[0]))
        kinds = (BY_FAMILY[program.family].kind,)
    for release in released_in(connection, [str(org) for org in served], facts.platform, kinds=kinds):
        if str(release.id) != order.key:
            continue
        named = release.orgs()
        if str(reader.org) in named:
            return reader.org
        return UUID(named[0])
    return reader.org


def _subject(  # noqa: PLR0917 - the parts of the session the rule judges
    connection: Connection,
    facts: Facts,
    reader: Reader,
    hosted: UUID | None,
    order: Order,
    raised_from: str | None = None,
) -> urgency.Subject:
    """The session as the rule of the hold by urgency judges it (ADR-1148 section 2), with the order the walk gave
    it: its source, whether it waits of its own, and the variant of the figure it draws on - the family of a further
    program it is pinned to, else by the model it runs on a subscription (`Reader.model`, as `Scope.family` ranks the
    candidates); it reads nothing. `hosted` is the hosted orchestrator an organization's subscriptions serve
    (`pool_org`); whether it is the hosted orchestrator without one is asked by the rule itself, only for a session it
    would otherwise hold (`_over`). `raised_from`: the urgency before the raise this decision is made for (ADR-1148
    section 3 point 3), None for every other look. For a session of an admin's private organization the organization
    whose figure judges it is the one whose subscription its order names (`figure_org`, `Subject.figure_org`, ADR-1907)
    - the only case that reads something; its hold stays the session's organization's (`Subject.org`, the row of
    `hub.urgency_hold`), as every hold."""
    assert facts.task is not None  # `SESSION` joins the task
    model = reader.model()
    judged = figure_org(connection, facts, reader, order)
    return urgency.Subject(
        session=facts.session,
        task=facts.task,
        org=reader.org,
        figure_org=None if judged == reader.org else judged,
        depth=facts.depth,
        hosted=hosted is not None,
        obeys=facts.obeys,
        urgency=facts.urgency,
        fable=model is not None and quotas.model_family(model) == quotas.FABLE,
        family=facts.pinned.family if facts.pinned is not None and facts.pinned.further else None,
        # a record of the owner's own sessions is no subscription of the organization the rule holds sessions on
        source=OWN if order.key is not None and order.key in reader.owned() else order.source,
        waits=order.wait_until is not None,
        now=facts.now,
        waiting=facts.waiting,
        raised_from=raised_from,
    )


def _no_platform(_connection: Connection) -> PlatformState | None:
    return None


def _once(facts: Facts) -> Pass:
    """The pass of the decision (`Facts.verified`); facts made without one get a pass without a platform state. Facts
    that carry no pass keep the one made here (`object.__setattr__` on the frozen dataclass), so every look of one
    decision shares it."""
    if facts.verified is None:
        object.__setattr__(facts, "verified", Pass(_no_platform))
    assert facts.verified is not None
    return facts.verified


def _over(
    connection: Connection,
    facts: Facts,
    subject: urgency.Subject,
    order: Order,
    current: Sequence[Any] | None = None,
) -> tuple[Order, urgency.Verdict | None]:
    """The rule of the hold by urgency laid over the walk's order (ADR-1148 section 4 point 1): a held order keeps the
    walk's access (kind, source, key) and waits until the hub's next look, without the choice of DFX access - a hold
    never moves a session to another access; every other order stays as the walk gave it.

    While the feature is off the rule adds nothing to a decision (ADR-1148 section 9 point 2, ADR-1191 section 6): no
    statement, no verdict (None). Only a current order that is still held (`CURRENT`, its reason `urgency_hold`) is
    judged then, which reads its open hold and ends it (`switch_off`); every other open hold the job `urgency.sweep`
    ends while the switch is off. While it is on, the open hold and the kept figure come from the decision's pass (one
    statement each per pass, `Pass.holds`, `Pass.figures`), and the rights profile is read only for a session the rule
    would otherwise hold (`_orchestrator`)."""
    on = urgency.enabled()
    if not on and (current is None or current[REASON_AT] != urgency.REASON):
        return order, None
    once = _once(facts)
    verdict = urgency.judge(
        connection,
        subject,
        on=on,
        figure=once.figures,
        held=once.holds,
        orchestrator=lambda: _orchestrator(connection, facts),
        open_pull=lambda: _open_pull(connection, subject),
    )
    if not verdict.hold:
        return order, verdict
    return Order(order.kind, order.source, order.key, wait_until=verdict.until, reason=urgency.REASON), verdict


def _judge(
    connection: Connection,
    facts: Facts,
    catalog: ModelCatalog,
    current: Sequence[Any] | None,
    *,
    adopting: bool = False,
    locked: bool = True,
    raised_from: str | None = None,
    defer: bool = False,
) -> Judged:
    """Walk the accesses of a session and compare the order with its current one (`decide`); it writes nothing.
    Without `locked` it also locks nothing (`changes`). `raised_from`: the decision is made for a raise of the task's
    urgency from this urgency (`decide`).

    `defer`: the pass runs inside a request (`decide` without `after_answer`, ADR-1148 section 4 point 4), and the
    rule of the hold by urgency only reads. An open hold that stands keeps its held order as always; a hold that would
    begin or end is left for the decision after the answer (`Judged.deferred`): a hold that would end keeps the
    current held order as it is (`holds`), a hold that would begin leaves the walk's order. While the switch is off
    such a pass reads nothing of the rule: an order still held stays as it is, and the job `urgency.sweep` ends its
    hold."""
    hosted = pool_org(connection, facts)
    # what the session runs on and keeps: its current order, or - adopted from a runner that chose itself - the
    # access that runner put it on, since the session started
    runs, since = _running(connection, facts, current) if adopting else (current, None)
    keep = None if runs is None else runs[2]
    reader = Reader(
        connection,
        facts,
        catalog,
        hosted or facts.org,
        keep,
        waits=runs is not None and _waiting(runs),
        locked=locked,
        gateway=_gateway(connection, facts),
        admin=() if hosted is not None else admin_served(connection, facts),
        on_marked=runs is not None and (runs[0], runs[1]) == ("subscription", OWN),
    )
    fixed = _fixed(facts)
    walked = fixed or _walked(connection, facts, reader, hosted, runs)
    # the hold by urgency over the walk's order, judged on the true times (`Facts.waiting` is without the offset)
    subject = _subject(connection, facts, reader, hosted, walked, raised_from)
    held_now = current is not None and current[REASON_AT] == urgency.REASON
    if defer and held_now and not urgency.enabled():
        # switched off: the order still held stays as it is; the job ends its hold and decides again
        assert current is not None  # `held_now` reads it
        kept = Order(current[0], current[1], current[2], reason=urgency.REASON)
        return Judged(kept, reader, since, holds=True, changed=False)
    order, verdict = _over(connection, facts, subject, walked, current)
    deferred = defer and verdict is not None and verdict.differs
    if deferred:
        assert verdict is not None  # `deferred` needs a verdict
        if verdict.opened is not None and held_now:
            # a hold that would end: the held order stays as it is until the decision after the answer
            assert current is not None  # `held_now` reads it
            kept = Order(current[0], current[1], current[2], reason=urgency.REASON)
            return Judged(kept, reader, since, holds=True, changed=False, deferred=True)
        # a hold that would begin (or end without a held order): the walk's order, no write of the rule
        order, verdict = walked, None
    # every wait - also the next look of a hold - is spread once, as
    # `facts_of` takes the offset off; an order fixed without a walk is not
    order = order if fixed is not None else spread(facts.session, order)
    if current is not None and _holds(current, order, reader):
        return Judged(order, reader, since, holds=True, changed=False)
    waits = _spreading(facts)
    if current is not None and order.wait_until is None and waits is not None:
        ends = verdict is not None and verdict.opened is not None and not verdict.hold
        if ends and verdict is not None and verdict.cause != urgency.URGENCY:
            # a hold the look ends while the session still waits for its own offset (`spread`): it stays held - its
            # order, its reason and its open row - until the session is really released, at the first look past the
            # offset; a raise of the urgency ends it at once, without the offset (ADR-1148 section 3 point 3)
            return Judged(order, reader, since, holds=True, changed=False)
        if not ends:
            # the release has passed, the session's own offset has not: it waits on as ordered (`spread`)
            order = Order(current[0], current[1], current[2], waits, current[3]["dfx_choice"])
    decided = (order.kind, order.source, order.key, order.wait(), applies(facts, order))
    changed = current is None or tuple(current[:REASON_AT]) != decided or (verdict is not None and verdict.differs)
    return Judged(
        order,
        reader,
        since,
        holds=False,
        changed=changed,
        subject=subject,
        verdict=verdict,
        deferred=deferred,
        pool=hosted,
    )


def _fixed(facts: Facts) -> Order | None:
    """The order of a session whose pinned combination decides it without a walk (module docstring, ADR-1027): no
    access with `combination_unavailable` - `feature_off` while the feature is off for a task pinned to another
    program, for the relayed family (`google`) `credential` while its owner holds no usable record of the pinned kind
    (`Facts.relay_record`), `relay` while no relay serves it (`Facts.relay_served`), else the relay order
    (`_pinned_order`): the relay is the only access such a session ever gets, never a record a runner could open. None
    for every other session: the walk decides.

    Once the task has read production logs a relayed family - outside the permitted provider families
    (`combinations.LOG_PROVIDERS`) - gets no access at all, whatever its record and relay (`_logs_bar`, ADR-775 section
    3 as amended on 2026-12-23): no access with `model_quota_exhausted`, as every step the logs bar (`order_of` with
    `Outcome.logs`); the hub fails closed itself and leaves it to no runner's check."""
    if facts.unavailable is not None:
        return Order(reason=combinations.UNAVAILABLE, detail=facts.unavailable)
    if facts.pinned is None or not facts.pinned.relayed:
        return None
    if _logs_bar(facts):
        return Order(reason=QUOTA)
    if not facts.relay_record:
        return Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)
    if not facts.relay_served:
        # no relay serves it (a subscription kind, no serving executor, a device without `model.relay`): the session
        # fails visibly, nothing else is tried
        return Order(reason=combinations.UNAVAILABLE, detail=combinations.RELAY)
    return _pinned_order(facts, Order(reason=UNAVAILABLE))


def _logs_bar(facts: Facts) -> bool:
    """The session's task has read production logs (`Facts.logs`) and its pinned combination lies outside the permitted
    provider families (`combinations.logs_permitted`; no pin: the walk's own rule, `walk` with `logs`): its pinned
    step is left out, fail closed (ADR-775 section 3 as amended on 2026-12-23). False for the second program's
    family `openai`: its sessions are treated exactly like the first program's."""
    return _barred(facts.logs, facts.pinned)


def _barred(logs: bool, pinned: combinations.Combination | None) -> bool:
    """The rule of `_logs_bar` on its two values, for `facts_of`, which applies it before it asks for the record and
    the relay of a relayed family."""
    return logs and (pinned is None or not combinations.logs_permitted(pinned.family, pinned.kind))


def _walked(
    connection: Connection,
    facts: Facts,
    reader: Reader,
    hosted: UUID | None,
    runs: Sequence[Any] | None,
) -> Order:
    """The order the walk of the session's steps gives (module docstring), the same for both agent programs, the
    rule of a duplicate account included: an own login gives way only where the session's device opens a verified
    record of the same account that serves the session's organization in its place
    (`agent_hub.subscriptions.opening`). A
    hosted orchestrator whose family production logs bar goes through the walk, which leaves every step out
    (`Outcome.logs`)."""
    program = _program(facts)
    if hosted is not None and (program is None or not _logs_bar(facts)):
        out = pooled(reader.serves, reader.look)
    else:
        kept = {} if facts.verified is None or facts.verified.shared is None else facts.verified.shared
        family = None if program is None else program.family
        # an owner's duplicate account is read once per pass of `decide_again` (no decision names an account), and only
        # for one whether the session's device opens a record that serves in its place
        platform = facts.platform
        others = _kept(
            kept,
            ("substitutes", facts.owner, family, platform is not None),
            lambda: opening.substitutes(connection, facts.owner, family, lambda: platform),
        )
        duplicate = bool(others) and _kept(
            kept,
            ("duplicate", facts.device, facts.org, facts.owner, others),
            lambda: bool(
                opening.opened_on(
                    connection,
                    [facts.device],
                    others,
                    owner=facts.owner,
                    org=facts.org,
                    private=facts.admin_on,
                )
            ),
        )
        # the owner's other records of the own sessions serve beside a marked one that is a duplicate
        reader.duplicate = duplicate
        duplicate = duplicate and not reader.owned()
        out = _staying(reader, runs, duplicate) or walk(
            facts.preference,
            facts.settings,
            reader.serves,
            reader.look,
            duplicate=duplicate,
            family=facts.family,
            logs=facts.logs,
            ended=reader.ended,
        )
    exhausted = out.choice and credit.exhausted(connection, facts.org, now=facts.now)
    # an unbound session's order with an access for a runner that obeys binds it (`bind`, `applies`)
    order = order_of(out, depth=facts.depth, credit_exhausted=exhausted, binds=facts.obeys and not facts.bound)
    if order == Order(reason=UNAVAILABLE) and _awaits_login(connection, facts, reader):
        # the reason stays the true one: no quota is used up
        until = recheck(facts.now, limits.PROBE, facts.waiting)
        order = Order(wait_until=until, dfx_choice=out.choice and not exhausted, reason=UNAVAILABLE)
    return _pinned_order(facts, order)


LAST_ACCESS = (
    "SELECT kind, source, chosen FROM hub.access_decision WHERE session_id = %s AND kind IS NOT NULL"
    " ORDER BY seq DESC LIMIT 1"
)
"""The newest order of a session that named an access, by the unique index of the log."""
RECORD_STORED = "SELECT 1 FROM hub.credential WHERE id = %s::uuid"


def _awaits_login(connection: Connection, facts: Facts, reader: Reader) -> bool:
    """A running child nothing serves now, although a login or a stored credential would (ADR-4686): it waits for that
    like for a blocked subscription. Without an access its runner would end it, and with it the instructions queued
    behind its turn. That is so while

    - a released subscription only needs a login (`TOKEN`), or the owner's own one is refused or needs one (`REFUSED`);
    - the credential it ran on last was deleted: it may be stored again (`_deleted`).

    A main session and a child that has not started get no access as before: the next prompt, the attempt after a stored
    credential (`agent_hub.sessions.model_kinds`) or the parent's next request starts them."""
    if facts.depth == 0 or reader.gateway is None:
        return False
    if any(candidate.reason == TOKEN and candidate.source == SHARED for candidate in reader.listed()):
        return True
    own = {step: found.state for step, found in reader.seen.items() if step in OWN_STEPS and reader.serves(step)}
    return REFUSED in own.values() or _deleted(connection, facts.session, own)


def _deleted(connection: Connection, session: UUID, own: Mapping[str, str]) -> bool:
    """The credential of the session's last access is stored no more: the owner's own one, whose step the walk found
    without a record (`own`: the state of each own step), or the record its order named. A record that is still stored
    but no longer released is no such case: a person ended its use."""
    row = connection.execute(LAST_ACCESS, (session,)).fetchone()
    if row is None:
        return False
    kind, source, key = row
    if source == OWN:
        return own.get(kind) == MISSING
    if source != SHARED or not limits.RECORD_RE.fullmatch(key or ""):
        return False
    return connection.execute(RECORD_STORED, (key,)).fetchone() is None


def _pinned_order(facts: Facts, order: Order) -> Order:
    """A pinned session that gets no access and has nothing to wait for fails with `combination_unavailable` and the
    detail `credential` (module docstring): its access kind has no record it could run on, and no other kind is tried.
    A session pinned to a relayed family that the relay serves (`_fixed` checked the record and the relay) gets the
    relay order: the pinned kind from the owner's own record (`OWN`), which only the central executor opens; the
    runner carries it out in the relay form. Every other order stays as the walk gave it."""
    if facts.pinned is not None and facts.pinned.relayed and facts.relay_record and facts.relay_served:
        return Order(facts.pinned.kind, OWN)
    if facts.pinned is None or order.kind is not None or order.wait_until is not None or order.reason != UNAVAILABLE:
        return order
    return Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)


def changes(connection: Connection, session_id: UUID | str, now: datetime, verified: Verified | None = None) -> bool:
    """A decision made again for the session would record a new order. Read without any lock - not the task row,
    not the lock of the audit chain, not `ACCESS_LOCK` -, so the periodic review of many sessions whose order stays
    the same holds up no placement (REVIEW.md "Blocking work in the wrong place"). The answer is a look, not the
    decision: the caller that gets True decides under the locks (`decide_again`), which reads everything again.
    False without a bound configuration and for a session that is not placed."""
    known = bound.access()
    facts = None if known is None else facts_of(connection, session_id, now, known.root_key, verified)
    if known is None or facts is None:
        return False
    piece = _piece(verified, facts.session, now)
    current = connection.execute(CURRENT, (facts.session,)).fetchone() if piece is None else piece.orders[facts.session]
    return _judge(connection, facts, known.catalog, current, locked=False).changed


_RUNS = "model_access, COALESCE(first_working_at, created_at) FROM hub.session WHERE id = "
RUNS = "SELECT " + _RUNS + "%s"
RUNS_OF = "SELECT id, " + _RUNS + "ANY(%s)"
"""`RUNS` of several sessions at once, each row behind its session's ID (`Piece`)."""
USED = (
    "SELECT input_tokens + output_tokens + cache_read_tokens + cache_write_tokens, updated_at"
    " FROM hub.usage_counter WHERE session_id = %s"
)
"""The tokens of a session as `agent_hub.subscriptions.sessions` counts them, and when the hub received its latest
`usage` item."""


def _gateway(connection: Connection, facts: Facts) -> str | None:
    """The upstream of the gateway a running child session holds (`GATEWAY`): by the access kind its runner reported
    (`hub.session.model_access`, set with its start and kept through a wait, when its order names no access). None
    for a main session - its runner suspends and resumes it on any kind - and for a child that has not started: its
    first access may be of any kind."""
    if facts.depth == 0:
        return None
    return GATEWAY.get(_runs(connection, facts)[0])


def _latest(connection: Connection, session: UUID) -> dict[str, Any] | None:
    """The subscription record that served the latest request of a session on a subscription (`current` of
    `agent_hub.subscriptions.sessions`), None when no record did - or when the hub cannot tell that it was the
    latest one. Only a request on a record writes a row of `hub.subscription_usage`; one on a token file, which a
    runner of before 2026-12-27 made, wrote none. So the newest record that served the session is what it runs on only

    - while every token of the session is on a record (`unattributed_tokens` 0: it never ran on anything else), or
    - while the session's latest usage is not later than that record's last use (`last_at`, the end of its
      five-minute slot): no later request went by without a record.

    Otherwise the session ran on a record first and on a token file since - a runner that chose itself moved it -,
    and the record is not what it runs on. The second rule is exact to the five-minute slot, and it compares the
    time the hub received the latest `usage` item, which may be later than its request: a session that had tokens
    without a record before and whose latest report crossed the end of the slot is not trusted either. Then nothing
    is kept, as for every session the hub cannot tell of (ADR-818 section 7)."""
    used = connection.execute(USED, (session,)).fetchone()
    tokens, latest = (0, None) if used is None else used
    found = served_one(connection, session, ("subscription", int(tokens), False))
    current: dict[str, Any] | None = found["current"]
    if current is None or found["unattributed_tokens"] == 0:
        return current
    assert latest is not None  # tokens without a record: the session has its row of usage
    # the newest record is the first of `served`, and `current` is that one
    return current if latest <= parse_time(found["served"][0]["last_at"]) else None


def _running(
    connection: Connection, facts: Facts, current: Sequence[Any] | None
) -> tuple[Sequence[Any] | None, datetime | None]:
    """What a session of a runner that chose its access itself actually runs on, in the form of a current order
    `(kind, source, key, wait, applied)` that a runner carried out, and since when; `(None, None)` when the hub cannot
    tell. The kind is the session's reported `model_access`; on a subscription the record that served its latest
    request says which one (`_latest`: the owner's own, or a further subscription). A session on a subscription whose
    latest request no record served was put on a token file by a runner of before 2026-12-27, which names the file
    nowhere: then the hub's own earlier order is the best it knows when that names a file, and otherwise nothing is
    kept. A token file is no access any more (ADR-538), so such a session gets a new choice. Never the hub's order
    alone: the old runner did not carry it out (ADR-818 section 7)."""
    kind, since = _runs(connection, facts)
    if kind is None:
        return None, None
    if kind != "subscription":
        return (kind, OWN if kind == "api_key" else None, None, None, True), since
    served = _latest(connection, facts.session)
    if served is not None:
        own = bool(served["primary"])
        return (kind, OWN if own else SHARED, None if own else served["subscription_id"], None, True), since
    if current is not None and current[1] == FILE:
        return (kind, FILE, current[2], None, True), since
    return None, None


def _waiting(current: Sequence[Any]) -> bool:
    """The session of the order `current` waits for an access, so any free one takes it. Not one with the mark `crossed`
    (`CROSSED_AT`) that only the hold by urgency pauses (`urgency.REASON`): its subscription serves it, and the hold
    moves no session to another access (ADR-1148 section 4 point 1), while a new walk would apply the crossing rules and
    take the subscription away. A session without the mark is walked anew under a hold."""
    if current[3] is None:
        return False
    crossed = len(current) > CROSSED_AT and bool(current[CROSSED_AT])
    return not (crossed and current[REASON_AT] == urgency.REASON)


def _staying(reader: Reader, current: Sequence[Any] | None, duplicate: bool) -> Outcome | None:
    """The walk that keeps a running session on the access it runs on (ADR-818 section 6: a session is moved only
    when its access must change; ADR-081 section 4: no flapping, a running session is never moved back): the walk
    with every other free access taken as used up, when it still reaches the step of the session's access and finds
    that free - the owner's preference still names the step, the crossing rules still allow it, its catalog serves
    the session's model. None for a session without an order a runner carried out, for one that waits (any free
    access takes it, `_waiting`), and when the access cannot stay: then the walk decides. A session whose order carries
    the mark `crossed` (`CROSSED_AT`) keeps exactly its subscription without the crossing rules, also while the hold by
    urgency pauses it."""
    if current is None or current[0] is None or _waiting(current) or not current[4]:
        return None
    step = str(reader.label(current[1], current[2], current[0]))

    def look(asked: str) -> Step:
        if asked == step:
            return reader.look(asked)
        found = reader.look(asked)
        return Step(USED_UP) if found.state == FREE else found

    facts = reader.facts
    crossed = len(current) > CROSSED_AT and bool(current[CROSSED_AT])
    out = walk(
        facts.preference,
        replace(facts.settings, own_to_dfx=True) if crossed else facts.settings,
        reader.serves,
        look,
        duplicate=duplicate,
        family=facts.family,
        logs=facts.logs,
        ended=reader.ended,
    )
    if out.found is None or out.found[0] != step or (crossed and out.found[1].key != current[2]):
        return None
    return out


def _holds(current: Sequence[Any], order: Order, reader: Reader) -> bool:
    """A session on the owner's own subscription keeps its order while the provider refuses that subscription and no
    other access is allowed (ADR-081 section 4 point 7): the refusal follows a renewal as a rule, the runner continues
    the session on the renewed record, and a session whose access was taken away instead would fail. With another
    access allowed the hub moves it like any session whose access cannot be used. The same for both agent programs, each
    with the record of its own family (`own_step`): the stored record ends the block (`limits.renewed`). A record the
    session's device cannot open or whose order its runner refused (`UNUSABLE`, `Step.shut`) or a used-up one is no such
    case; neither is a pin whose steps name no subscription (a
    relayed family, an API key), nor a task that has read production logs while its pinned family is outside the
    permitted provider families: its step is left out, fail closed (ADR-775 section 3 as amended on 2026-12-23,
    `_logs_bar`)."""
    own = current[1] == OWN or current[2] in reader.owned()
    if order.kind is not None or current[0] != "subscription" or not own:
        return False
    facts = reader.facts
    if _further(facts):
        program = _program(facts)
        if program is None or program.kind != "subscription" or _logs_bar(facts):
            return False
    found = reader.look("subscription")
    return found.state == REFUSED and found.shut is None


def _written(
    connection: Connection,
    facts: Facts,
    order: Order,
    former: moves.Former | None,
    *,
    label: str | None,
    catalog: ModelCatalog,
    task: TaskRow | None,
    effects: Effects | None,
    held: bool = False,
) -> list[Notification]:
    """What the hub writes with a recorded order for a runner that obeys (ADR-818 section 6;
    `agent_hub.models.moves`); the notification rows of a switch. `label`: the access label of the order
    (`Reader.label`).

    - The wait of a main session follows its order (`hub.session.wait_until`, `dfx_choice`, `wait_at`); a decision
      made again also sends the `session` frame and derives the task (`task`: its locked row) when the wait changed,
      or when a hold by urgency began or ended with the order (`held`, ADR-1148 section 6 point 4) - a hold that takes
      over the time of a quota wait still ahead keeps the wait as it is (`recheck`), and so does a release that the
      quota wait takes over, yet the task's attention record changes with the hold. Once per decision, never twice.
      The placement of a session derives its task itself, after the decision. An order of a subagent that names no
      access, or ends such a wait, derives the task as well (`held`): its record shows what a subagent that stands
      still waits for (ADR-4686).
    - A session that ran on an access before (`former`): another access label is a switch (`moves.switched`); a
      subscription of the organization that does not cover the session's model is `model_unavailable` while the
      session has to wait for one that does, and `renewed` when another subscription of the organization takes it
      (`moves.stayed`, HOT-26); so is the owner's own subscription that refuses the session's model, of either agent
      program (`Step.why`, amendment of 2026-12-28)."""
    if not facts.obeys:
        return []
    until = None if order.kind is None else order.wait_until
    waits = facts.depth == 0 and moves.wait(connection, facts.session, until, order.dfx_choice, facts.now)
    if (waits or held) and task is not None:
        sink = Effects() if effects is None else effects
        sink.org_frame(task.org_id, "session", session_rows.session_frame(connection, facts.session))
        refresh_task(connection, task, facts.now, HUB, sink)
    if former is None or task is None:
        return []
    session = _moved(facts, order, catalog)
    if label is not None and label != former.access:
        return moves.switched(connection, task, session, former, label, now=facts.now)
    if former.why != moves.MODEL:
        return []
    cause = moves.MODEL_UNAVAILABLE if label is None or order.wait_until is not None else moves.RENEWED
    return moves.stayed(connection, task, session, former.access, cause, now=facts.now)


def _moved(facts: Facts, order: Order, catalog: ModelCatalog) -> moves.Session:
    """The session as the audit of a move names it: the model it runs, and the model the order's access serves it
    with when its catalog allows the session's model (None: that access's default)."""
    program = _program(facts)
    served = order.kind is not None and (
        facts.model in catalog.allowed[order.kind]
        if program is None
        else combinations.model_allowed(catalog, program, facts.model)
    )
    return moves.Session(facts.session, facts.device, facts.running, facts.model if served else None)


NEWEST_SWITCH = (
    "SELECT detail->>'cause', detail->>'to_access' FROM hub.audit"
    f" WHERE task_id = %s AND action = '{moves.ACTION}' ORDER BY seq DESC LIMIT 1"
)
"""The task's newest `session.model_switched` row, through the partial index `audit_task_rare` as
`agent_hub.tasks.read.MODEL_SWITCH_SQL` reads it (the action a literal, so a generic plan matches the index's
predicate): one row by the index, whatever the task's history."""


def _first_wait(
    connection: Connection,
    facts: Facts,
    order: Order,
    refusing: str | None,
    *,
    catalog: ModelCatalog,
    task: TaskRow,
) -> list[Notification]:
    """The task's event of a first order that waits on an access refusing the session's model (`Reader.refusing`):
    the audit `session.model_switched` with the cause `model_unavailable` and the notification of the task's owner,
    exactly as a session that ran on that access writes it (`_written`, `moves.stayed`), for both agent programs and
    for the owner's own subscription as for the organization's. The session has no former order to carry the reason:
    the hub's attempt after a start that failed on the refused model (`agent_hub.sessions.recovery`), whose failure
    reached the hub before the refusal, so the failed session was no longer live when the refusal decided the sessions
    on the access again (`limits.sessions_on`), or any new session placed while the refusal holds. Once per task and
    access: nothing when the task's newest model switch already says the same (`NEWEST_SWITCH`), so a further attempt
    or session of the task that waits for the same refusal writes no second event."""
    if refusing is None or not facts.obeys or facts.depth != 0:
        return []
    newest = connection.execute(NEWEST_SWITCH, (task.id,)).fetchone()
    if newest is not None and tuple(newest) == (moves.MODEL_UNAVAILABLE, refusing):
        return []
    session = _moved(facts, order, catalog)
    return moves.stayed(connection, task, session, refusing, moves.MODEL_UNAVAILABLE, now=facts.now)


_CURRENT = "kind, source, key, wait, applied, cause->>'reason', crossed FROM hub.session_access WHERE session_id = "
CURRENT = "SELECT " + _CURRENT + "%s"
"""The current order of a session as far as a new decision is compared with it (`(kind, source, key, wait,
applied)`), the reason it names (`REASON_AT`; read for the hold by urgency only: `_over`, `_waiting`) and its mark
`crossed` (`CROSSED_AT`)."""
CURRENTS = "SELECT session_id, " + _CURRENT + "ANY(%s)"
"""`CURRENT` of several sessions at once, each row behind its session's ID (`Piece`)."""
REASON_AT = 5
"""The place of the order's reason in a row of `CURRENT`, after the five columns a decision compares."""
CROSSED_AT = 6
"""The place of the mark `crossed` in a row of `CURRENT` (hub migrations 20261227164741_session_access_crossed
and 20261228100237_session_access_crossed_held, the second for the sessions the hold by urgency paused then): the
session ran on this subscription of the organization before the one walk applied the crossing rules to its program, and
it keeps exactly that one while it stays eligible (`_staying`). No decision sets it; one for another subscription clears
it (`RECORD`)."""


def decide_placed(
    connection: Connection,
    session_id: UUID | str,
    now: datetime,
    *,
    trigger: str,
    effects: Effects | None = None,
    after_answer: bool = False,
    placing: TaskRow | None = None,
) -> Order | None:
    """`decide` for the callers that get no configuration, with what `agent_hub.scheduler.settings` bound; before
    the first binding no decision is made and the log line `access.undecided` says so. The notification rows of the
    decision go out after the caller's commit with its `effects`. `after_answer` as for `decide`: no caller of a
    placement names it, so a placement never begins a hold itself (the decision after its answer does). `placing` as
    for `decide`: the placement's locked task row."""
    known = bound.access()
    if known is None:
        LOG.warning("access.undecided session=%s trigger=%s reason=unbound", session_id, trigger)
        return None
    return decide(
        connection,
        session_id,
        now,
        trigger=trigger,
        catalog=known.catalog,
        root_key=known.root_key,
        effects=effects,
        after_answer=after_answer,
        placing=placing,
    )


TASKS = "SELECT DISTINCT task_id FROM hub.session WHERE id = ANY(%s) ORDER BY task_id"


def lock_tasks(connection: Connection, sessions: Iterable[UUID]) -> None:
    """Lock the task rows of `sessions` in one statement, in the order of the task IDs: two callers never hold them in
    different orders. A caller that writes audit rows for several sessions takes them all here first, right after the
    lock of the audit chain (`taskstate.lock_tasks` takes it before the first row; `decide_again`,
    `agent_hub.models.occasions.end_blocks`). Which tasks they are is read before that lock."""
    found = connection.execute(TASKS, (sorted(set(sessions)),)).fetchall()
    lock_rows(connection, [task for (task,) in found])


def decide_again(
    connection: Connection,
    sessions: Sequence[UUID],
    now: datetime,
    *,
    trigger: str,
    effects: Effects | None,
    notices: list[Notification] | None = None,
    adopting: bool = False,
    verified: Verified | None = None,
    raised_from: str | None = None,
    after_answer: bool = False,
) -> list[UUID]:
    """Decide again for `sessions` (`decide` with `again`, and with `adopting` for `adopt`), in the order of their
    IDs; the sessions asked. `raised_from`: the decisions are made for a raise of their task's urgency from this
    urgency (`agent_hub.urgency.task_fields`, ADR-1148 section 3 point 3). `after_answer` as for `decide`: only the
    periodic review, the job `urgency.sweep` and the notification worker name it. The task
    rows of all of them are locked first, in the order of their IDs, after the global audit lock (`lock_tasks`), so two
    callers never hold them in different orders and none waits for the audit lock while it holds a row. A session whose
    order stays the
    same gets no new one. Without a bound configuration nothing is decided (`access.undecided`)."""
    known = bound.access()
    if known is None:
        for session in sessions:
            LOG.warning("access.undecided session=%s trigger=%s reason=unbound", session, trigger)
        return []
    asked = sorted(set(sessions))
    # the audit lock and every task row first, in one order, before the first decision (which holds both already)
    lock_tasks(connection, asked)
    # one pass for all of them: the platform state and each organization's figure are read once (ADR-1191 section 4),
    # and the open holds of all of them in one statement at the first ask - after the task rows are locked, so a hold
    # read before (a look of `changes`) is read again
    verified = _pass(verified, known.root_key)
    verified.holds.expect(asked)
    # the organizations' subscriptions are read once for all of them, in this transaction only (`Pass.shared`)
    verified.shared = {}
    try:
        for session in asked:
            decide(
                connection,
                session,
                now,
                trigger=trigger,
                catalog=known.catalog,
                root_key=known.root_key,
                again=True,
                adopting=adopting,
                effects=effects,
                notices=notices,
                verified=verified,
                raised_from=raised_from,
                after_answer=after_answer,
            )
    finally:
        verified.shared = None
    return asked


UNADOPTED = (
    "SELECT s.id FROM hub.session s LEFT JOIN hub.session_access a ON a.session_id = s.id WHERE s.device_id = %s"
    " AND s.state NOT IN ('stopped', 'failed') AND (a.session_id IS NULL OR (a.kind IS NOT NULL AND NOT a.applied))"
    " ORDER BY s.id"
)
"""The live sessions on a device without an order, or with an order that names an access and is no placement."""


def adopt(connection: Connection, device: UUID, now: datetime, effects: Effects | None = None) -> list[UUID]:
    """A device announced that its runner obeys the access orders (ADR-818 section 7): the hub decides again for its
    live sessions that have no order or one made for a runner that chose itself, so that order becomes a placement
    that counts; the sessions asked. Each session keeps the access it actually runs on - the one its runner chose,
    not the order the hub made meanwhile and no runner carried out (`_running`) -, and it is placed there since it
    started, not since this order (`record`). The runner reads the orders with the device state of the
    connection it announced the feature on; `effects` carries what else follows from an order (the `session` frame
    of a wait the hub writes now) and is sent by the caller after its commit."""
    sessions = [UUID(str(row[0])) for row in connection.execute(UNADOPTED, (device,)).fetchall()]
    return decide_again(connection, sessions, now, trigger=RUNNER, effects=effects, adopting=True)


# --- the order on the wire ---

ORDERS = (
    "SELECT session_id, seq, kind, source, key, wait, cause FROM hub.session_access WHERE session_id = ANY(%s::uuid[])"
)


def orders_read(sessions: Iterable[UUID | str]) -> kept_reads.Read:
    """The read of `orders`."""
    return kept_reads.Read(ORDERS, (uuid_array(sorted({str(session) for session in sessions})),))


def orders(connection: Connection, sessions: Iterable[UUID | str]) -> dict[str, dict[str, Any]]:
    """The current access order of each of `sessions` that has one, as the runner gets it (`sessions[].access` of
    `GET /v1/device/state`, `child_access` of a registration answer; ADR-818 section 5): `{seq, kind, wait, cause}`
    with `source` for an own access or a subscription of the organization, `subscription_id` for a further
    subscription; `file` only in an order of before 2026-12-27 on a token file, which the runner refuses (ADR-538).
    `kind` is null for a session that gets no access; `cause` then names the reason. The runner decides nothing by the
    organization that serves a hosted orchestrator, so its order does not name it (`POOL`)."""
    found: dict[str, dict[str, Any]] = {}
    for session, seq, kind, source, key, wait, cause in kept_reads.rows(connection, orders_read(sessions)):
        told = {name: value for name, value in cause.items() if name != POOL}
        order: dict[str, Any] = {"seq": seq, "kind": kind, "wait": wait, "cause": told}
        if source is not None:
            order["source"] = source
        if source == SHARED:
            order["subscription_id"] = key
        elif source == FILE:
            order["file"] = key.removeprefix(f"{OPERATOR}:")
        found[str(session)] = order
    return found
