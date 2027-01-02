"""The limits of the model accesses, kept centrally (KONZEPT E-73, ADR-818 section 6; `hub.access_limit`,
`hub.access_observation`).

A runner reports what the gateway of a session observed (`access_observation`, `agent_hub.models.outbox`); it marks
nothing. The hub keeps the limits with the rules the runner had (`agent_runner.model.exhaustion`, `model.limits`),
unchanged in value:

An **access key** names one access that can run out: the record ID of a further subscription, `own:<owner>` of an
owner's own subscription and `dfxkey:<device>` of the per-device DFX key of an org device (`ACCESS_KEY`: the key an
access order stands for; an API key and the platform key of a platform device have none). The own subscription of a
session whose task is pinned to a further program's family (`openai`, `google`, ADR-1027) is `own:<family>:<owner>`, and
the refusal of its own API key is kept under `apikey:<family>:<owner>` (`own_key`, `own_api_key`): another record than
the first program's, so no observation, refusal or success of such a session touches the first program's limits, nor the
other way round. Its limits follow the rules of an own subscription below; the hub applies them in the session's own
step (`agent_hub.models.access.own_step`).

`observe(connection, seen, now)` judges one observation and keeps it (`hub.access_observation`, with what the hub made
of it as `effect`):

- an order that was never carried out, or an access without a key: nothing (`none`);
- within `GRACE` after the order that put the session on the access was made: nothing (`grace`) - the request may still
  have carried the access before. A later order that only begins, moves or ends a wait on the same access starts no new
  `GRACE` (`_ORDERED`), also when the waiting order names no access, as a subagent's: since every `429` is decided at
  once, each refusal of a session that waits for its only
  subscription and resumes there would else fall within the grace of its own newest order, and no streak would ever
  come together. The exception is a `401`/`403` of a session that ran on no other access before (`Observed.before`:
  every earlier order of it that named an access named this one and was carried out - a first placement above all).
  Such a refusal is judged at once: a token
  that dies before a measuring device reports it and before a session older than `GRACE` is refused is hit only by
  new sessions, each fails within seconds, and every refusal fell within `GRACE` of the session's first order, so
  none blocked the record and the next session was placed on it again (ADR-818 amendment of 2026-12-17); the same
  holds for a `model_not_in_plan` of such a session (`FIRST_PLACEMENT_FACTS`, amendment of 2026-12-28): a model the
  provider refuses at the session's start makes its `refused_model` limit at once, for both agent programs. A `429`
  within `GRACE` is graced for every session, a first placement too. A graced `429` keeps the access from the refused
  session alone ("The refused session" below); one whose wait ends when the session's former access is free again is
  `late`: it answers a request that still carried that one;
- `402` of a DFX key: `exhausted` until `at + DFX_KEY`, again at each further one;
- `model_not_in_plan` of a subscription: `refused_model` for that model until `at + REFUSED_MODEL`, and for a record
  only while its version is the refused one;
- `429` of an own subscription counts towards its streak - unless the owner's primary record was written within
  `GRACE` before it or after it: a `429` names no record version (`agent_hub.outbox.bodies`), so it is judged by the
  time of the write as every observation without one (below) - also every `429` of a request made before the write:
  that request may still have carried the former login, so its late `429` is nothing (`none`) and marks no new login
  used up; a `401`/`403` of it blocks it (`blocked`, ADR-081 section 4 point 7) until its record changes (`renewed`:
  a new version or the removal of the record ends the block) or -
  while the block is not confirmed (`_OWN_WORKS`) - a readable reading of the current version taken after the block
  shows its token works (`read`) -
  unless the record was written within `GRACE` before the refusal or after it: that request may still have carried
  the token the renewal revoked. A refusal that names the record version its gateway held (`record_version`) is
  judged by it, as for a record of the organization below (`_own_replaced`): one that names another version than the
  owner's primary record holds now is nothing, one that names the current version is nothing while the record was
  written within `REACH` before it or after it. Only the owner's own sessions run on it, so the limit of the untrusted
  guest does not apply. The block counts for every session of the owner (`agent_hub.models.access.own_refusal`,
  ADR-818 amendment of 2026-12-16);
- a subscription of the organization (a further subscription) follows the limit of the untrusted
  guest: one session acts against at most one of them within `ONE_ACT` (a forged observation cannot take the whole pool
  away). A `429` defers it for new placements until the provider's time, at least `SHORTEST_WAIT` and at most `DEFER`,
  which it is without a time (`deferred`), and counts towards its streak; further
  `429` of the session that deferred it count as well (`counted`), any other observation of a session that acted
  within `ONE_ACT` is ignored (`limited`). A `429` of a subscription marked used up already is `counted` and no act:
  it tells nobody anything new, and in a wave each session must stay able to mark the subscription it moves to. A
  `401`/`403` blocks it (`blocked`) until its version changes (a new login)
  or until its current version is shown to work after the block ("A record that works again" below). A `401`/`403` of a
  record is judged by the record version it names (`record_version`, the version the session's gateway was provisioned
  from, `_replaced`): one that names another version than the record's current one is nothing (`none`) - an older one is
  the refusal of a token a later write of the record replaced (a renewal revokes the former token at once), a newer one
  the refusal of a version the hub does not hold yet -, makes no limit and is no act of the session. One that names the
  current version is nothing as well while the record was written within `REACH` before the refusal or after it: the
  runner names the version its gateway held when the guest journaled the answer, so a request sent with the former token
  just before the gateway got the new one names the new one (two clocks, the guest's and the host's). Later, one that
  names the current version blocks that version, and the block carries the version the observation names, never a newer
  one: a refusal that reaches the hub before the write of the renewal blocks the old version only, and the write ends
  the block. An observation without the version (a runner before it) is judged by the time of the hub's write instead: a
  `401`/`403` of a record written within `GRACE` before the refusal or after it is nothing (`none`), as for an own
  subscription; a request that still carried the former token later than `GRACE` after the write blocks the record;
- a **streak** of `STREAK` counted `429` within `STREAK_WINDOW` without a success in between marks the access
  `exhausted` until `at + PROBE`, unless it is marked already;
- a counted `429` (`deferred` or `counted`) whose provider asks for a wait longer than `STREAK_WINDOW` (`retry_after`,
  FIX-02 amendment 2026-12-11) marks the access `exhausted` until `at + retry_after` at once - at most `LONGEST_WAIT`
  (8 days, the longest limit of a subscription: the runner's `model.retry.LIMIT_WAIT_S`) - unless it is marked
  already; the mark carries the reason `retry_after`. The continuations of the runner follow that wait, so no streak
  would come together within the window, and the session would leave the access only after the next quota reading.
  A shorter wait counts towards the streak as before. The long wait of a graced or ignored `429` marks nothing for
  anybody, whoever else was told the same: neither is an act, so `ONE_ACT` would not bound what sessions that agree
  could mark, and only the refused session leaves the subscription. The wait is the
  untrusted guest's word: besides the cap, a reading that shows the access free ends such a mark (`read`), so a forged
  wait does not keep a subscription away beyond that reading. It must be taken `SETTLED` after the refusal, since the
  figures lag, and show no full window but the week of one model that resets when the wait ends (`frees`). A success is
  an answered request of a session on the access (`success`, from its `usage` item; kept as a row only while a streak
  is open).

**The refused session** (`rate_limited`, ADR-818 amendments of 2026-12-22 and 2026-12-31). Whatever a `429` means for
everybody, the access is none for the session that got it until the provider's time (`Turned`), and the hub decides it
again right after the push. A deferral moves nobody else: it says that a subscription is crowded now, not that it is
used up, so it only keeps new placements away for minutes.

`at` is the device's time, never later than the hub's (`agent_hub.models.outbox` bounds it).

A limit ends by its `until`, by a new version of its record, or by a newer fact (`read`: a reading that shows the
access used up carries the provider's own release, so it replaces a streak mark; a streak mark that a reading does not
confirm keeps its probe time, because the figures may lag; a mark from a provider's `retry_after` ends at a reading
that shows the access free). A newer fact sets `ended_at` and names itself in `ended_by` (`reading`, `success`,
`version`; NULL for an end made before the column existed and for the end of an own subscription's block by its stored
record). Nothing is deleted (E-66).

**A new version of an own subscription** ends its blocks (`renewed`) - they hold no more from its commit on, also while
their end is not written yet (`_RENEWING`) -, and its `exhausted` marks - of a streak and of a
provider's `retry_after` alike, with `ended_by` `version`, in the transaction of the record's write (`renewed_marks`) -
unless the hub can tell that the new version is a login of the same account (a renewal of the stored login by its
device, or an upload that names the account the current version was named with,
`agent_hub.subscriptions.accounts.same`): a new login of another account (a
setup token above all, whose quota no reading shows) is tried at once instead of waiting until the former login's
release. If it is used up too, the rules above mark it again: at once by a `429` whose `retry_after` is longer than
`STREAK_WINDOW`, else by a streak of `STREAK` counted `429` within it. The automatic re-store of
the same login (a device's renewal, the owner tool's sync every few hours) keeps the marks: ending them would place
every waiting session of the owner on it again at each re-store, for nothing.

**A record that works again.** A block of a subscription record of the organization ends by itself, without a person,
when the record's current version is shown to work after the block (measured 2026-12-11 to 2026-12-14: 54 blocks, each
from one `401`, almost all of a request that still carried the token a renewal had just revoked, held 1.5 to 7.5 hours
while the record had free quota):

- a readable reading of the record (`read`; a reading the usage endpoint refused, `unavailable`, never reaches it)
  taken after the block and after the record's current version was written (`updated_at`): the usage endpoint
  accepted the token of that version. The organization's subscription of a further program's family (its primary
  record of `<family>_subscription`, ADR-1882 as amended on 2026-12-21) is read by its measuring device under the
  family's key of the organization (`own:<family>:<org>`), while its sessions are ordered and limited under the
  record's ID: such a reading is applied to the record's key as well (`agent_hub.models.outbox.quota_read`), so it
  ends the record's blocks and the hub decides again for the record's sessions like for every record of the
  organization;
- an answered request (`worked`, from a `usage` item with output tokens and the request's time `at`) of a session
  whose order in effect at `at` - the newest order the hub made for it up to then - named the record and was carried
  out, made after the block and after the current version was written. An item without `at` (an older runner) ends
  nothing: it may report a request made before the block.

A confirmed block ("Bounded flapping" below) ends by neither.

The block holds only while its `identity` is the record's version (`_ACTIVE`), so the end concerns that version
alone; a write that kept the login leaves its block to be ended by the same fact (`_SAME_LOGIN`), which then shows
that this login works, while the block itself holds no more. The block of an own subscription ends with that write and
is never changed again: there the kept reading shows it (`agent_hub.models.refused_login`). The key of an own
subscription names its owner, so its block names the record it was made for (`identity`), and everything a block proves
it proves of that record alone (`OF_RECORD`); it goes with the record when that is moved (`_follow`). A block the hub
kept before 2027-01-01 names none: it proves nothing, and the next reading or stored record ends it.

**Bounded flapping**: the usage endpoint may accept a token whose model requests the provider refuses. Then a reading
would end each block and the sessions placed there would be refused again, at the cost of a session each
time. Two rules bound that, both read from stored rows only (`ended_by`, `identity`, `at`, `ended_at`, the `success`
rows of `hub.access_observation`, the placements of `hub.session_access`): the hub answers from its database.

- **Probation** (`probation`): after a reading or an answered request ended the newest block of the record's current
  version, the record is unproven until an answered request on it made after that end (`worked` keeps it as a row
  `success`; the request that ended the block is made at the end and does not count), at most for `CONFIRMED_WITHIN`
  after the end. While it is unproven, the decision places one session at a time on it: a further session finds it
  deferred until `PROBATION_SPACING` (600 s, the time of one act of a session, `ONE_ACT`) after the newest order made
  since the end that runs another live session on it (`agent_hub.models.access.candidates`), and waits for that or
  takes another access. A record that really works leaves probation with the next answer of a session on it.
- **Confirmation**: a block made within `CONFIRMED_WITHIN` (24 hours) after an earlier block of the same login (a
  write that keeps the login raises the version and changes nothing of this, `_LOGIN_AT`) was ended - by a reading or
  by an answered request - is confirmed when the refused session ran on an order the hub made since that end (its
  order in effect at the block's `at`, `hub.access_decision`): neither a reading nor an answered request ends it, only
  a new version (a new login or a renewal); nor does one end a later block of that login, whichever order its session
  ran on. Only a session placed on the record after the end can confirm a block - every session the decision placed
  there since the end, on probation one at a time (`PROBATION_SPACING` apart) and after it: it was provisioned with
  the token of the current version. A session on an older order may still hold a token a renewal revoked (the race
  after a renewal, also when its gateway was provisioned anew in place without a new order), so its refusal makes an
  ordinary block that the next reading ends. 24 hours is longer than one version of a record lives between two
  automatic renewals (measured up to 7.5 hours).

So a version whose model requests the provider really refuses costs, per 24 hours: the sessions on it that were
refused before its first block moved them; after a reading or an answered request ended that block, the one session on
probation, and one more for each further `PROBATION_SPACING` in which the session on probation made no request; and
only when an answered request made after that end ends the probation, the sessions the hub then places on it at once.
The next block of that version within 24 hours by a session placed since the end is confirmed and holds until a new
version; refusals of sessions on older orders cost one session each and are ended by the next reading.

A healthy record pays for this: after the race block of a renewal is ended, its sessions wait for the one session on
probation (at most `PROBATION_SPACING` each, or until its first answer); and when a session placed on it since that
end is refused for another reason of the same version within 24 hours of the end - one unrelated `401`/`403` -, also
after the probation ended, the record is blocked until its next version (the next automatic renewal or a login), as
before this rule.

A success is the untrusted guest's word: the `usage` item is made from what the gateway of the session journaled.
A guest can forge an answered request only for a record its session's order named at that time, and it cannot end a
confirmed block, nor a block of an own subscription or a DFX key (only a reading of its measuring
device ends the block of an own subscription). Forged answers therefore cost at most
what the bound above names: a forged end of the first block puts the record on probation (one session, refused, then
confirmed), and a forged end of the probation lets the sessions placed at once after it be refused, once per version
and 24 hours - the first of them confirms the block.

**A token file** (`operator:<label>`, `OPERATOR`) is no access any more (ADR-538, amended 2026-12-27): the hub orders no
session on one, an observation of a session that still ran on one makes no limit (`none`, also within `GRACE`), a
runner's refusal of an order that still names one makes none either (`refuse`; the hub decides again for the session),
and the limits kept under such a key before stay as they are, read by nothing.

**The runner's own check** (ADR-818 section 5): a runner that refuses an access order provisions nothing and reports
`access_refused`. `refuse` keeps that as a limit of kind `runner_refused` on the access the order named, with the
runner's reason: for `RUNNER_REFUSED_TIME`, on that device only, and for a record only while its version is the
refused one. It is the state of nobody else: another device may open the same record - also the organization's
record of a further program, which the runner of the session's device opens like the organization's first-program
subscriptions (`access._program_reads`, ADR-1882 amendment of 2026-12-23). An own API key and the
platform key of a platform device cannot run out and have no access key; their refusal is kept under `apikey:<owner>`
and `platform:<device>`. `refused` answers until when an access is refused on a device. A refusal because the
device's catalog does not serve the session's model (`MODEL_NOT_SERVED`) is a fact of that model, not of the access:
it is kept the same way, but it holds for the session it refused alone (`refuses`), which the decision then moves off
the access on that device, while every other session there keeps it (second review of #2229, L1).

Readers: `active`, `states` and `of` give the limits that hold now; `state` is the one state of a subscription for
"My subscriptions", the model picker and the decision alike (`blocked` before `exhausted` before `deferred`:
`agent_hub.models.quotas.further_usage`, `own_release`); `marks` the reasons that hold for one
session only (`refuses_model` for its model, `runner_refused` on its device); `sessions_on` the live sessions on an
access and `undecided` those whose order is older than a limit of its access that holds; `unserved` whether a live
session has an order without an access, which neither of them finds.
"""

from __future__ import annotations

import contextlib
import contextvars
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import PROGRAM_FAMILIES, SUBSCRIPTION, find
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.subscription_kinds import SUBSCRIPTIONS, SubscriptionKind

Connection = psycopg.Connection[Any]
FULL = 100.0
"""The use in percent at which a window is used up."""

OWN, OPERATOR, DFX_KEY = "own:", "operator:", "dfxkey:"
API_KEY, PLATFORM = "apikey:", "platform:"
"""The prefixes of the accesses that cannot run out; only a refusal of the runner is kept under them (`refuse`)."""
EXHAUSTED, BLOCKED, DEFERRED = "exhausted", "blocked", "deferred"
REFUSED_MODEL, RUNNER_REFUSED = "refused_model", "runner_refused"
STATE_KINDS = (BLOCKED, EXHAUSTED, DEFERRED)
"""The kinds that make the state of a subscription for everybody, the strongest first."""
REFUSES_MODEL = "refuses_model"
"""The reason a candidate is excluded for while a `refused_model` limit holds for the session's model."""
COUNTED, GRACED, LATE, IGNORED, NONE, SUCCESS = "counted", "grace", "late", "limited", "none", "success"
"""What the hub made of an observation besides a limit's kind (`effect`). `late`: a `429` within `GRACE` whose wait ends
when the access the session ran on before is free again (`_late`)."""
MODEL_NOT_IN_PLAN = "model_not_in_plan"
STREAK = 3
STREAK_WINDOW = timedelta(seconds=300)
PROBE = timedelta(seconds=900)
DEFER = timedelta(seconds=300)
LONGEST_WAIT = timedelta(days=8)
"""The longest mark a provider's `retry_after` makes: the longest limit of a subscription, a week and a day of margin
(the same time as the runner's `agent_runner.model.retry.LIMIT_WAIT_S`)."""
RETRY_AFTER = "retry_after"
"""The reason of an `exhausted` mark made from a provider's `retry_after` (a free reading ends it, `read`)."""
SHORTEST_WAIT = timedelta(seconds=60)
"""The least time a `429` keeps an access from new placements and from the refused session, however short the wait its
provider names: a wait of a few seconds would let the decision right after the push put the session back on it."""
SETTLED = DEFER
"""How long after a refusal with a long wait a reading must be taken to end what the refusal made (`read`, `holds`):
the usage figures lag behind the refusals, so one taken right after a `429` still shows quota and would send every
session back into it. No longer than the deferral everybody accepts for a `429` anyway; it also bounds what a forged
wait costs."""
SAME_RESET = timedelta(seconds=120)
"""Two ends this close are one reset: a wait in whole seconds from the time of a request and the reset time of a
reading differ by the request's way and by two clocks."""
GRACE = timedelta(seconds=60)
REFUSALS = frozenset({"401", "403"})
"""The provider's refusals of an access's credential: within `GRACE` they count for a session that ran on no other
access before (`Observed.before`)."""
RATE_LIMIT = "429"
FIRST_PLACEMENT_FACTS = REFUSALS | {MODEL_NOT_IN_PLAN}
"""The observations that count within `GRACE` for a session that ran on no other access before: the refusals of the
credential and the refusal of the session's model (`model_not_in_plan`). A `429` is none of them: within `GRACE` it
marks nothing for anybody, also on a first placement - the time of an observation is the device's word, so a session
could date its first refusal where it costs it no act - and only the refused session leaves (`rate_limited`). No
request of such a session can have carried
another access, so a model refused at the session's start is a fact about this access and its model, for both agent
programs alike (amendment of 2026-12-28: before it, every such refusal was graced, no `refused_model` limit was made,
and the next session started on the same model again)."""
REACH = timedelta(seconds=180)
"""How long after the hub's write of a renewed record a refusal that names its new version is still taken for a
request that carried the former token: a runner names the version its gateway held when the guest journaled the
answer, and a request sent just before the gateway got the new version is answered after it. The latest refusal of the
former token on a device other than the renewing one was measured 138 s after the write (production, 2026-12-11 to
2026-12-14); 180 s is a margin over that, not a bound. The cost: a freshly written record whose token is really dead
is not blocked by its refusals for up to this long."""
ONE_ACT = timedelta(seconds=600)
DFX_KEY_TIME = timedelta(seconds=120)
REFUSED_MODEL_TIME = timedelta(hours=6)
RUNNER_REFUSED_TIME = timedelta(seconds=300)
"""An access the runner of a device refused is no access on that device for this time (the time after which the
runner tried an own record that did not open again, `agent_hub.models.access.RECHECK`)."""
MODEL_NOT_SERVED = "model_not_served"
"""The runner's reason when the catalog of its device does not serve the session's model on the ordered access
(`agent_runner.model.orders.MODEL_NOT_SERVED`): a fact of that model on that device, not of the credential. Its
refusal holds for the session it refused alone (`Limit.session`, `refuses`), so another session on the same access
and device whose model the runner serves keeps it (second review of #2229, L1)."""
CONFIRMED_WITHIN = timedelta(hours=24)
"""A block of a record made within this time after a reading or an answered request ended an earlier block of the same
version, by a session whose order in effect was made since that end, is confirmed: only a new version ends it; also the
longest time of a probation (module docstring, "Bounded flapping")."""
PROBATION_SPACING = ONE_ACT
"""While a record is on probation, a further session is placed on it only this long after the newest placement on it
(module docstring, "Bounded flapping")."""
ENDED_BY_READING, ENDED_BY_SUCCESS, ENDED_BY_VERSION = "reading", "success", "version"
"""The newer facts that end a limit (`ended_by`); `version`: a new version of an own subscription ended its `exhausted`
mark (`renewed_marks`)."""
RECORD_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
"""An access key that is the ID of a subscription record."""

PROGRAM_JOIN = (
    " LEFT JOIN hub.task_combination pc ON pc.task_id = s.task_id AND pc.provider_family IN ("
    + ", ".join(f"'{family}'" for family in sorted(PROGRAM_FAMILIES))
    + ") LEFT JOIN hub.session_combination psc ON psc.session_id = s.id"
)
"""The pin of the session `s`'s task to a family of a further program (`PROGRAM_FAMILIES`), as `pc`: every statement
that names `ACCESS_KEY` or `LIMIT_KEY` joins it once (the task's combination is its primary key, so the join adds no
row), instead of a sub-select per row and per use of the family - one probe or one hashed join for many sessions."""
PROGRAM_FAMILY = "(NULLIF(COALESCE(psc.provider_family, pc.provider_family), 'claude') || ':')"
"""`<family>:` of the session `s` that runs a family of a further program - by its own combination, which may name the
first program's family in a task of the second one, else by its task's pin (`PROGRAM_JOIN`) -, else NULL:
the part of the key of its own access that keeps it apart from the first program's (`own_key`)."""
ACCESS_KEY = (
    "CASE WHEN {key} IS NOT NULL THEN {key}"
    " WHEN {order}.kind = 'subscription' AND {order}.source = 'own' THEN 'own:' || COALESCE("
    + PROGRAM_FAMILY
    + ", '') || s.owner_id::text"
    " WHEN {order}.kind = 'platform' AND d.kind <> 'platform' THEN 'dfxkey:' || s.device_id::text END"
)
"""The access key of an access order (`{order}`: `hub.session_access` or `hub.access_decision`, `{key}` its key
column) of the session `s` on the device `d`, with the task's pin `pc` joined (`PROGRAM_JOIN`); the own subscription
of a session pinned to a further program's family is `own:<family>:<owner>` (`own_key`)."""


def own_key(owner: UUID | str, family: str | None = None) -> str:
    """The key of the owner's own subscription: `own:<owner>` of the first program, `own:<family>:<owner>` of a
    further program's family (`PROGRAM_FAMILIES`) - its own record, whose limits never touch the first program's."""
    return f"{OWN}{owner}" if family is None else f"{OWN}{family}:{owner}"


def owned(key: str) -> tuple[str | None, str]:
    """The family (None: the first program) and the owner of the key of an own subscription (`own_key`)."""
    family, _sep, owner = key[len(OWN) :].rpartition(":")
    return family or None, owner


def dfx_key(device: UUID | str) -> str:
    return f"{DFX_KEY}{device}"


def own_api_key(owner: UUID | str, family: str | None = None) -> str:
    """The key a refusal of the owner's own API key is kept under (it cannot run out: no other limit names it):
    `apikey:<owner>` of the first program, `apikey:<family>:<owner>` of a further program's family."""
    return f"{API_KEY}{owner}" if family is None else f"{API_KEY}{family}:{owner}"


def platform_key(device: UUID | str) -> str:
    """The key a refusal of the platform key of a platform device is kept under (as `own_api_key`)."""
    return f"{PLATFORM}{device}"


@dataclass(frozen=True)
class Refused:
    """The refusal of an access order by the runner's own check (`access_refused`, ADR-818 section 5)."""

    session: UUID
    seq: int
    org: UUID
    device: UUID
    reason: str


@dataclass(frozen=True)
class Limit:
    """One limit that holds: the access, its kind, since when and until when (None: no known end), the model of a
    `refused_model` and the device it was observed on."""

    key: str
    kind: str
    at: datetime
    until: datetime | None
    model: str | None
    device: UUID
    session: UUID | None = None
    """The one session a `runner_refused` limit holds for: the refused session of a refusal of its model
    (`MODEL_NOT_SERVED`); None for every other limit, which holds for every session."""


def _login_key(entry: SubscriptionKind) -> str:
    """`own_key` of the own login of a registered kind, without its owner: which families have a key of their own says
    the one table of the combinations (`Combination.further`)."""
    combination = find(entry.program, entry.family, SUBSCRIPTION)
    assert combination is not None  # every registered kind is a combination
    return own_key("", entry.family if combination.further else None)


_RENEWING = (
    "l.kind = 'blocked' AND EXISTS (SELECT 1 FROM hub.access_pending p WHERE p.decided_at IS NULL"
    " AND p.occasion = 'credential' AND NOT p.removed AND p.record_id IS NULL"
    " AND p.user_id = CASE WHEN starts_with(l.access_key, '" + OWN + "') THEN right(l.access_key, 36)::uuid END"
    " AND l.created_at <= p.requested_at AND l.access_key = CASE p.kind"
    + "".join(f" WHEN '{entry.kind}' THEN '{_login_key(entry)}'" for entry in SUBSCRIPTIONS)
    + " END || p.user_id::text)"
)
"""The limit `l` is a block of an own subscription that a login stored since has ended, while the worker of
`hub.access_pending` has not written that end yet (`renewed`): the open row of the login, by `access_pending_user_open`.
The end counts from the commit of the login, for every reader and without a lock, so no request writes it: the end goes
with a task row and an audit row per session that ran on through the block (#4724). A block kept after the login holds.
The worker ends the blocks in a transaction before the one that closes the row, so a block never holds in between."""
_HOLDING = (
    " FROM hub.access_limit l"
    " LEFT JOIN hub.credential c ON c.id = CASE WHEN l.access_key ~ %(record)s THEN l.access_key::uuid END"
    " WHERE l.access_key = ANY(%(keys)b) AND l.ended_at IS NULL AND l.at <= %(now)s"
    " AND (l.until IS NULL OR l.until > %(now)s)"
    " AND (l.identity IS NULL OR c.id IS NULL OR l.identity = c.version::text)"
    " AND NOT (" + _RENEWING + ")"
)
"""SQL: the limits `l` of some keys that hold at a time."""
_ACTIVE = (
    "SELECT l.access_key, l.kind, l.at, l.until, l.model, l.device_id,"
    " CASE WHEN l.kind = 'runner_refused' AND l.reason = '"
    + MODEL_NOT_SERVED
    + "' THEN l.session_id END"
    + _HOLDING
    + " ORDER BY l.access_key, l.at, l.id"
)
"""The limits that hold for some keys. The keys go in psycopg's binary format (`%b`), here and in the other statements
the access decision sends every candidate's key with (`_RATE_LIMITED`, `_PROBATION`, `assigned.COUNT`,
`access.NEEDS_LOGIN`): its text format quotes every element with a regular expression in Python
(ADR-1191, as `agent_hub.audit.chain` found for its insert)."""


_WATCHED: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar("agent_hub_limits_watched", default=None)
"""The access keys `active` was asked for in this context while a caller collects them (`watched`)."""


@contextlib.contextmanager
def watched() -> Iterator[set[str]]:
    """Collect the access keys whose limits are read in this context until the block ends: every reader of an access
    asks `active` for its key, so these are the accesses the result depends on. The stored model list keeps them with
    its row, and a write that names one of them computes the row again (`agent_hub.models.lists`, ADR-5092)."""
    found: set[str] = set()
    token = _WATCHED.set(found)
    try:
        yield found
    finally:
        _WATCHED.reset(token)


def active(connection: Connection, keys: Iterable[str], now: datetime) -> dict[str, list[Limit]]:
    """The limits of `keys` that hold at `now` (module docstring), oldest first per key."""
    return active_sent(connection, keys, now)()


def active_sent(connection: Connection, keys: Iterable[str], now: datetime) -> Callable[[], dict[str, list[Limit]]]:
    """`active` in two steps, as `rate_limited_sent`: its statement is sent now, the call of the result reads it."""
    wanted = sorted(set(keys))
    if not wanted:
        return dict
    collected = _WATCHED.get()
    if collected is not None:
        collected.update(wanted)
    answer = connection.execute(_ACTIVE, {"keys": wanted, "now": now, "record": RECORD_RE.pattern})

    def read() -> dict[str, list[Limit]]:
        found: dict[str, list[Limit]] = {}
        for key, kind, at, until, model, device, session in answer.fetchall():
            found.setdefault(key, []).append(Limit(key, kind, at, until, model, device, session))
        return found

    return read


def state(found: Sequence[Limit]) -> Limit | None:
    """The one limit that makes the state of a subscription for everybody (`STATE_KINDS`), None while none holds: the
    strongest kind, of several of it the one that ends last."""
    for kind in STATE_KINDS:
        held = [limit for limit in found if limit.kind == kind]
        if held:
            return max(held, key=lambda limit: (limit.until is None, limit.until or limit.at))
    return None


def states(connection: Connection, keys: Iterable[str], now: datetime) -> dict[str, Limit]:
    """`state` of each of `keys` that has one."""
    return states_in(active(connection, keys, now))


def states_in(held: dict[str, list[Limit]]) -> dict[str, Limit]:
    """`states` over the limits that hold, as `active` reads them (one read serves the states and the marks)."""
    found = {key: state(limits) for key, limits in held.items()}
    return {key: limit for key, limit in found.items() if limit is not None}


def states_of(connection: Connection, keys: Mapping[str, Sequence[str]], now: datetime) -> dict[str, Limit]:
    """`state` of each subscription of `keys` over the limits of every access key it is kept under (one read for all of
    them): a record of an organization under its ID, the primary one of a further program under the family's key of the
    organization as well (`own_key` with the family), as the access decision joins them."""
    held = active(connection, [key for named in keys.values() for key in named], now)
    found = {name: state([limit for key in named for limit in held.get(key, [])]) for name, named in keys.items()}
    return {name: limit for name, limit in found.items() if limit is not None}


def of(connection: Connection, key: str, now: datetime) -> Limit | None:
    """`state` of one access key."""
    return states(connection, [key], now).get(key)


def refuses(limit: Limit, devices: AbstractSet[UUID], session: UUID | None) -> bool:
    """`limit` is a refusal of the runner of one of `devices` that holds for `session`: every such refusal, except a
    refusal of a model (`MODEL_NOT_SERVED`), which holds for the session it refused alone (`Limit.session`; `session`
    None: a caller that asks for no session, for which such a refusal holds not)."""
    if limit.kind != RUNNER_REFUSED or limit.device not in devices:
        return False
    return limit.session is None or limit.session == session


def marks(
    connection: Connection,
    keys: Iterable[str],
    now: datetime,
    *,
    model: str | None,
    device: UUID,
    session: UUID | None = None,
) -> dict[str, str]:
    """The reasons that exclude `keys` for one session only: `runner_refused` on its device (`refuses`), else
    `refuses_model` for its model."""
    return marks_in(active(connection, keys, now), model=model, device=device, session=session)


def marks_in(
    held: dict[str, list[Limit]], *, model: str | None, device: UUID, session: UUID | None = None
) -> dict[str, str]:
    """`marks` over the limits that hold, as `active` reads them (one read serves `marks` and `refusals`)."""
    found: dict[str, str] = {}
    devices = frozenset({device})
    for key, limits in held.items():
        if any(refuses(limit, devices, session) for limit in limits):
            found[key] = RUNNER_REFUSED
        elif any(limit.kind == REFUSED_MODEL and limit.model == model for limit in limits):
            found[key] = REFUSES_MODEL
    return found


def refusals(connection: Connection, keys: Iterable[str], now: datetime, *, model: str | None) -> dict[str, datetime]:
    """Until when each of `keys` refuses `model` (the latest end of its `refused_model` limits that hold; such a
    limit always has one): the time a session that has no other access waits for (ADR-081 section 4 point 8)."""
    return refusals_in(active(connection, keys, now), model=model)


def refusals_in(held: dict[str, list[Limit]], *, model: str | None) -> dict[str, datetime]:
    """`refusals` over the limits that hold, as `active` reads them."""
    found: dict[str, datetime] = {}
    for key, limits in held.items():
        ends = [
            limit.until
            for limit in limits
            if limit.kind == REFUSED_MODEL and limit.model == model and limit.until is not None
        ]
        if ends:
            found[key] = max(ends)
    return found


RATE_LIMITED = "rate_limited"
"""The reason a candidate is excluded for one session only after the session's own `429` on it (`rate_limited`)."""
COUNTS_FOR_SESSION = (DEFERRED, COUNTED, IGNORED, GRACED, LATE)
"""The effects of a `429` that exclude its access for the session that got it (`rate_limited`): every one that is a
fact about the record of now - a deferral, a counted one, one the limit of the untrusted guest ignored for everybody
else, and since 2026-12-31 also one within `GRACE`: whether it came from this access or from the one before, the session
cannot go on where it is told to wait, and the exclusion costs nobody else anything."""


@dataclass(frozen=True)
class Turned:
    """A session was refused on an access with a `429` (`rate_limited`): when last, and until when the provider asked it
    to stay away."""

    at: datetime
    until: datetime

    def holds(self, windows: Iterable[Mapping[str, Any]] | None, read_at: datetime | None, now: datetime) -> bool:
        """The access is still none for the session at `now`, given its newest reading: a long wait ends early at a
        reading taken `SETTLED` after the refusal that shows the access free (`frees`), as the mark for everybody does
        (`read`). A reading of a device whose clock runs ahead of the hub's does not say when it was taken: it ends
        nothing before the hub's time has reached it."""
        if windows is None or read_at is None or not self.at + SETTLED <= read_at <= now:
            return True
        return not frees(full_until(windows, read_at), self.until)


def full_until(windows: Iterable[Mapping[str, Any]], at: datetime) -> list[datetime | None]:
    """The resets of the windows of a reading taken at `at` that are full (`FULL`), of the whole subscription and of one
    model alike; None for one without a known reset. A window whose reset has passed is free again."""
    full = [window["resets_at"] for window in windows if window["used_percent"] >= FULL]
    ends = [None if resets is None else parse_time(resets) for resets in full]
    return [resets for resets in ends if resets is None or resets > at]


def frees(full: Sequence[datetime | None], until: datetime) -> bool:
    """A reading that does not show the whole subscription used up, and whose full windows reset at `full`, shows that a
    wait until `until` holds no more: no window is full, or only the week of one model that resets when the wait ends -
    then the refusal was about that model, whose sessions the reading itself keeps away, and every other model runs."""
    return all(resets is not None and abs(until - resets) <= SAME_RESET for resets in full)


_RATE_LIMITED = (
    "SELECT access_key, max(at), max(at + CASE WHEN retry_after IS NULL OR effect = 'late' THEN %(defer)s"
    " ELSE LEAST(GREATEST(retry_after * interval '1 second', %(shortest)s), %(longest)s) END)"
    " FROM hub.access_observation WHERE session_id = %(session)s AND at > %(since)s"
    " AND access_key = ANY(%(keys)b) AND status = '429' AND effect = ANY(%(effects)s) GROUP BY access_key"
)
"""The session's own `429` of `keys` that may still hold (index `access_observation_session`): a late one is a fact
about the former access, so its long wait says nothing of this one."""


def rate_limited(connection: Connection, session: UUID, keys: Iterable[str], now: datetime) -> dict[str, Turned]:
    """Those of `keys` that refused a request of `session` with a `429`, while the provider's wait holds
    (`agent_hub.models.access.candidates`): at least `SHORTEST_WAIT`, at most `LONGEST_WAIT`, and `DEFER` when the
    provider named none. A subscription of the organization takes the
    `429` of one session as a deferral for new placements only and keeps every session on it (the limit of the
    untrusted guest, `access.KEPT`), and an answered request of any other session on it ends a streak; so under a
    burst refusal of a crowded subscription nothing moved the refused session, and the runner's continuation of its
    turn was refused on the same subscription again and again. This mark concerns the refused session alone - the
    guest's word costs only its own session -, so it needs no limit of the untrusted guest: it holds for any
    subscription the session was refused on, also after it acted on another within `ONE_ACT`."""
    return rate_limited_sent(connection, session, keys, now)()


def rate_limited_sent(
    connection: Connection, session: UUID, keys: Iterable[str], now: datetime
) -> Callable[[], dict[str, Turned]]:
    """`rate_limited` in two steps: its statement is sent now, the call of the result reads the answer. Within a
    pipeline (`agent_hub.operations.register`) independent reads sent first and read afterwards wait for the database
    once together instead of once each (ADR-1191); outside of one the statement is answered when it is sent."""
    wanted = sorted(set(keys))
    if not wanted:
        return dict
    values = {
        "session": session,
        "since": now - LONGEST_WAIT,
        "keys": wanted,
        "effects": list(COUNTS_FOR_SESSION),
        "defer": DEFER,
        "shortest": SHORTEST_WAIT,
        "longest": LONGEST_WAIT,
    }
    answer = connection.execute(_RATE_LIMITED, values)
    return lambda: {str(key): Turned(at, until) for key, at, until in answer.fetchall() if until > now}


_RENEWED_MARKS = (
    "UPDATE hub.access_limit SET ended_at = GREATEST(at, %s), ended_by = %s WHERE access_key = %s"
    " AND kind = 'exhausted' AND ended_at IS NULL AND (until IS NULL OR until > %s)"
)
"""End the `exhausted` marks of an own subscription that still hold at a new version of it (`renewed_marks`), never
before a mark's own `at`: the credential routes read the time of the write once they hold the owner's principal, so a
mark is never later than it there; `GREATEST` is the backstop for a caller that passes a time before a mark's `at`."""


def renewed_marks(connection: Connection, owner: UUID | str, at: datetime, family: str | None = None) -> int:
    """A new version of the owner's own subscription that is not a login of the same account (module docstring: "A
    new version of an own subscription"): its `exhausted` marks that still hold end, with `ended_by` `version`
    (nothing is deleted, E-66) - of the first program's record, or with `family` of that further program's record only
    (`own_key`). Called in the transaction of the record's write (`agent_hub.models.occasions.new_version`, which
    names the lock order), so the end never depends on the decision after its commit. The number of marks ended."""
    return int(connection.execute(_RENEWED_MARKS, (at, ENDED_BY_VERSION, own_key(owner, family), at)).rowcount)


_CARRIED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at, reason)"
    " SELECT gen_random_uuid(), %(record)s, l.kind, l.at, l.until, l.org_id, l.session_id, l.device_id, l.created_at,"
    " l.reason FROM hub.access_limit l WHERE l.access_key = %(key)s AND l.kind = 'exhausted' AND l.ended_at IS NULL"
    " AND (l.until IS NULL OR l.until > %(now)s)"
)
"""The `exhausted` marks of an own subscription that hold, once more under its record's ID (`carry`), or the
other way (`carry_back`)."""


def carry(connection: Connection, key: str, record: UUID, now: datetime) -> int:
    """The own subscription kept under `key` (`own_key`) is limited under its record's ID from now on
    (`agent_hub.subscriptions.store.carry`): its `exhausted` marks that still hold are kept there as well, without a
    version, so the write that brought this about does not end them - the account is used up whoever it serves. A
    block holds no more there: a new version of a record ends it. What it proves of the login goes along (`_follow`).
    The number of marks."""
    _follow(connection, key, str(record), record, now)
    return int(connection.execute(_CARRIED, {"record": str(record), "key": key, "now": now}).rowcount)


_REPORTED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at, reason)"
    " SELECT gen_random_uuid(), %(record)s, %(kind)s, LEAST(q.at, %(now)s), q.until, q.org_id, NULL, q.device_id,"
    " %(now)s, %(reason)s FROM (SELECT l.at, l.until, l.device_id, COALESCE(%(org)s::uuid, (SELECT m.org_id"
    " FROM hub.org_member m WHERE m.principal_id IN (l.device_id, l.owner_id)"
    " ORDER BY m.principal_id = l.device_id DESC, m.removed_seq IS NULL DESC, m.org_id LIMIT 1)) AS org_id"
    " FROM hub.quota_limit l WHERE l.owner_id = %(owner)s AND (l.until IS NULL OR l.until > %(now)s)) q"
    " WHERE q.org_id IS NOT NULL"
)
_END_REPORTED = (
    "UPDATE hub.quota_limit SET until = %(now)s WHERE owner_id = %(owner)s AND (until IS NULL OR until > %(now)s)"
)


def carry_reported(connection: Connection, owner: UUID, record: UUID, now: datetime, *, org: UUID | None = None) -> int:
    """The limit an older runner reported of the owner's own subscription (`hub.quota_limit`) that still holds, kept as
    an `exhausted` mark under its record's ID (`agent_hub.subscriptions.store.carry`). It is what a runner said, as a
    provider's `retry_after`, so a reading that shows the record free ends it as well (`read`). It names no session, and
    as organization `org`, the record's new owner, else one of the device that reported it or of the owner. The number
    of marks."""
    values = {"record": str(record), "owner": owner, "now": now, "org": org, "kind": EXHAUSTED, "reason": RETRY_AFTER}
    return int(connection.execute(_REPORTED, values).rowcount)


def end_reported(connection: Connection, owner: UUID, now: datetime) -> None:
    """The limit an older runner reported of the owner's own subscription is about a record that is the own one no more:
    it ends now, its row stays."""
    connection.execute(_END_REPORTED, {"owner": owner, "now": now})


def carry_back(connection: Connection, record: UUID, key: str, now: datetime) -> int:
    """The other way of `carry`: the record is its owner's own subscription from now on and limited under `key`. The
    marks an earlier own subscription left there end, those of the record that still hold are kept there, and they end
    under its ID, so that a later `carry` finds one truth. An ended mark is ended by the new version. What its blocks
    prove of the login goes along (`_follow`). The number of marks kept."""
    _follow(connection, str(record), key, record, now)
    connection.execute(_RENEWED_MARKS, (now, ENDED_BY_VERSION, key, now))
    kept = int(connection.execute(_CARRIED, {"record": key, "key": str(record), "now": now}).rowcount)
    connection.execute(_RENEWED_MARKS, (now, ENDED_BY_VERSION, str(record), now))
    return kept


_RENEWS = (
    "SELECT DISTINCT session_id FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL"
    " AND created_at <= %s ORDER BY session_id"
)
"""The sessions of the blocks `renewed` would end (`renews`)."""


def renews(connection: Connection, owner: UUID | str, family: str | None, *, stored: datetime) -> list[UUID]:
    """The sessions whose refusals made the blocks the own subscription stored at `stored` ends (`renewed`), by ID, read
    without a lock; none when it ends no block."""
    rows = connection.execute(_RENEWS, (own_key(owner, family), stored)).fetchall()
    return [UUID(str(row[0])) for row in rows]


def renewed(
    connection: Connection,
    owner: UUID | str,
    at: datetime,
    family: str | None = None,
    *,
    stored: datetime | None = None,
) -> list[UUID]:
    """The owner's own subscription record changed (a new version, a new record or its removal): the blocks of it
    end (module docstring; nothing is deleted, E-66) - of the first program's record, or with `family` of that
    further program's record only (`own_key`). With `stored`, the time of the record's write, only the blocks the hub
    kept by then: a block a refusal of the new record made after it holds (a decision made again later,
    `agent_hub.models.pending`). The sessions whose refusals made them, by ID."""
    rows = connection.execute(
        "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL"
        " AND created_at <= COALESCE(%s::timestamptz, created_at) RETURNING session_id",
        (at, own_key(owner, family), stored),
    ).fetchall()
    return sorted({UUID(str(row[0])) for row in rows})


# --- observations ---


@dataclass(frozen=True)
class Observed:
    """One observation of a session's gateway (module docstring): the access key of the order it was made under
    (None: none, or the order was never carried out) and the time the session was put on that access
    (`provisioned`, `_ORDERED`): an order that only changes its wait there begins no new `GRACE`."""

    session: UUID
    seq: int
    org: UUID
    device: UUID
    key: str | None
    status: str
    model: str | None
    at: datetime
    provisioned: datetime
    retry_after: int | None = None
    """The provider's `Retry-After` of a `429` in seconds, else None."""
    record_version: int | None = None
    """The version of the subscription record the session's gateway was provisioned from (a refusal of a further
    subscription, reported by a runner that knows it), else None."""
    before: bool = True
    """The session may have run on another access before the order (`ordered_before`): an earlier order of it named
    another access, or named one and no runner carried it out. False for a session whose earlier orders all named this
    access or none (an order without a kind: a wait, no access) - its first placement above all: no request of it can
    have carried an access before, so a `401`/`403` within `GRACE` is a fact about this access (`_judge`). Past the
    grace it is not asked, and the read may have ended before it found out: True then says nothing (`_ORDERED`)."""


_ORDERED = (
    "SELECT CASE WHEN o.applied THEN "
    + ACCESS_KEY.format(key="o.chosen", order="o")
    + " END, (SELECT min(r.decided_at) FROM hub.access_decision r WHERE r.session_id = o.session_id"
    " AND r.seq <= o.seq AND r.seq >= COALESCE(e.since, 1) AND (r.kind IS NOT NULL OR r.seq = o.seq)),"
    " e.since IS NOT NULL FROM hub.access_decision o JOIN hub.session s ON s.id = o.session_id"
    " JOIN hub.device d ON d.id = s.device_id"
    + PROGRAM_JOIN
    + " LEFT JOIN LATERAL (SELECT CASE WHEN x.other THEN p.seq + 1 ELSE p.seq END AS since"
    " FROM hub.access_decision p CROSS JOIN LATERAL (SELECT NOT p.applied OR "
    + ACCESS_KEY.format(key="p.chosen", order="p")
    + " IS DISTINCT FROM "
    + ACCESS_KEY.format(key="o.chosen", order="o")
    + " AS other) x WHERE p.session_id = o.session_id AND p.seq < o.seq AND p.kind IS NOT NULL"
    " AND (x.other OR p.decided_at <= %(settled)s::timestamptz)"
    " ORDER BY p.seq DESC LIMIT 1) e ON true WHERE o.session_id = %(session)s AND o.seq = %(seq)s"
)
"""The order `seq` of a session: its access key, the time the session was put on that access and whether an earlier
order of the session may have provisioned another access (`Observed.before`) - one with a kind that named another
access, or one with a kind that no runner carried out (that runner chose its access itself). An order without a kind
provisions nothing and is always stored as not applied (`agent_hub.models.access.applies`), so it is none of them.
The time is that of the first order with a kind after the newest such earlier one (`e`): an order that only begins,
moves or ends a wait on the same access starts none, also when the waiting order named no access (a subagent's), and
neither does a wait without an access before a move to another one: that access has the time of its own order.

The log of a session grows for its whole life, so the read goes backwards from the order and ends at the first one that
settles the question: such an earlier order, or one on the same access made at `settled` or before, `GRACE` before the
observation. For that observation the grace is over whatever came before, so the read changes none of its effects: the
time it gives is past the grace as well, and `Observed.before`, True then, is not asked. Every observation within the
grace gets the time and the `before` of the whole log, however early its device dates it. Without `settled` (NULL) only
an order on another access ends the read.

Of the orders with a kind the read takes those made after `settled` and one more: a few for an observation of now, all
of them for one dated before the session's first order. The orders without a kind of one uninterrupted wait right
before them are passed over one by one (`tests/platform/hub/models/test_limits_ordered_timing.py`)."""


def _before(at: datetime, span: timedelta) -> datetime | str:
    """The time `span` before `at`, as the parameter of a statement. `at` is a device's word and may be the earliest
    time a `datetime` holds: where nothing that early can be expressed it is the database's `-infinity`, no cutoff, so
    the item is judged as every very early one and never fails the push of its device."""
    try:
        return at - span
    except OverflowError:
        return "-infinity"


def ordered(
    connection: Connection, session: UUID, seq: int, at: datetime | None = None
) -> tuple[str | None, datetime] | None:
    """The access key of the session's order `seq` (None for an order no runner carried out, or an access without a
    key) and the time the session was put on it (`_ORDERED`); None for an order the hub never made. `at`: the time of
    the observation it is read for, past whose grace the read ends; without it the time is exact for every one."""
    found = ordered_before(connection, session, seq, at)
    return None if found is None else found[:2]


def ordered_before(
    connection: Connection, session: UUID, seq: int, at: datetime | None = None
) -> tuple[str | None, datetime, bool] | None:
    """`ordered` with `Observed.before`: whether an earlier order of the session may have provisioned another
    access. A time so early that `GRACE` cannot be taken from it is read without a cutoff, as the whole log."""
    settled = None if at is None else _before(at, GRACE)
    row = connection.execute(_ORDERED, {"session": session, "seq": seq, "settled": settled}).fetchone()
    return None if row is None else (row[0], row[1], bool(row[2]))


_ACTED = (
    "SELECT access_key FROM hub.access_observation WHERE session_id = %s AND effect IN ('deferred', 'blocked')"
    " AND at > %s ORDER BY at DESC, received_at DESC, id DESC LIMIT 1"
)


_VERSION = "SELECT version FROM hub.credential WHERE id = %s"


def _replaced(connection: Connection, seen: Observed, key: str) -> bool | None:
    """A refusal that names the version of its record (`record_version`): True when the record holds another version
    now (module docstring: the refusal is no fact about the record of now), False when it holds that version; None
    when the observation names none or the record is removed: the refusal is judged as before."""
    if seen.record_version is None or not RECORD_RE.fullmatch(key):
        return None
    row = connection.execute(_VERSION, (key,)).fetchone()
    return None if row is None else int(row[0]) != seen.record_version


def _pool(connection: Connection, seen: Observed, key: str) -> tuple[str, datetime | None]:
    """A `401`, `403` or `429` of a subscription of the organization: the effect and the end of the limit it makes
    (module docstring: the limit of the untrusted guest). A refusal that names another version than the record's
    current one, a refusal of the current version of a record written within `REACH` before it or after it, and a
    refusal without a version of a record written within `GRACE` before it or after it, make nothing and are no act
    of the session."""
    if seen.status != "429":
        replaced = _replaced(connection, seen, key)
        guard = GRACE if replaced is None else REACH
        if replaced or _renewed_since(connection, key, _before(seen.at, guard)):
            return NONE, None
    acted = connection.execute(_ACTED, (seen.session, _before(seen.at, ONE_ACT))).fetchone()
    if seen.status == "429":
        if acted is None and _marked(connection, key, seen.at):
            # everybody knows already: no new limit and no act, so the session can still mark the one it moves to
            return COUNTED, None
        if acted is None:
            # until the provider's own time; a wait longer than that is the mark for everybody (`_long_wait`), and a
            # deferral that outlived it would hold on after a reading ended the mark
            wait = _wait(seen)
            return DEFERRED, seen.at + (DEFER if wait is None else min(max(wait, SHORTEST_WAIT), DEFER))
        return (COUNTED if acted[0] == seen.key else IGNORED), None
    return (BLOCKED if acted is None else IGNORED), None


def _judge(seen: Observed, connection: Connection) -> tuple[str, datetime | None]:
    """The effect of an observation (module docstring) and, for an effect that is a limit's kind, its end."""
    key = seen.key
    if key is None or key.startswith(OPERATOR):
        return NONE, None  # no access, or a token file, which is none any more (module docstring): never `grace`
    if seen.at - seen.provisioned < GRACE and (seen.before or seen.status not in FIRST_PLACEMENT_FACTS):
        return (LATE if _late(connection, seen) else GRACED), None
    if key.startswith(DFX_KEY):
        return (EXHAUSTED, seen.at + DFX_KEY_TIME) if seen.status == "402" else (NONE, None)
    return _subscription(connection, seen, key)


def _subscription(connection: Connection, seen: Observed, key: str) -> tuple[str, datetime | None]:
    """`_judge` for an observation of a subscription that counts."""
    if seen.status == MODEL_NOT_IN_PLAN:
        return REFUSED_MODEL, seen.at + REFUSED_MODEL_TIME
    if seen.status == "402":
        return NONE, None
    if key.startswith(OWN):
        # judged by the version it names like a record of the organization (`_pool`): a late refusal of a token a
        # rotation replaced is no fact about the record of now; a `429` names no version (`outbox.bodies`), so it is
        # judged by the time of the write, as every observation without one: a late `429` of the former login is no
        # fact about the new one
        replaced = _own_replaced(connection, seen, key)
        guard = GRACE if replaced is None else REACH
        if replaced or _renewed_since(connection, key, _before(seen.at, guard)):
            return NONE, None
        return (COUNTED if seen.status == "429" else BLOCKED), None
    return _pool(connection, seen, key)


_OWN_VERSION = "SELECT version FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary"


def _own_replaced(connection: Connection, seen: Observed, key: str) -> bool | None:
    """`_replaced` for the owner's own subscription (`own_key`): True when the observation names another version than
    the owner's primary record of the key's program holds now, False when it names that one; None when it names none
    or the owner has no such record."""
    if seen.record_version is None:
        return None
    row = connection.execute(_OWN_VERSION, _own_login(key)).fetchone()
    return None if row is None else int(row[0]) != seen.record_version


_OWNER_SHARED = "SELECT 1 FROM hub.principal WHERE id = %s FOR SHARE"
"""Taken before `_RENEWED` against the write of a new version: `agent_hub.models.occasions.new_version` takes the
owner's principal `FOR UPDATE` (`agent_hub.credentials.records.lock_owner`), a row that exists also before the first
record and after a removal. A judgement during that write waits for it; `_RENEWED`, a statement of its own with a new
snapshot, then reads the new `updated_at`, so a late `429` of the former login never leaves a mark the new version did
not end."""
_RENEWED = "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary AND updated_at > %s"
FIRST_SUBSCRIPTION = "claude_subscription"
"""The credential kind of the first program's own subscription; a further program's is `<family>_subscription`."""
_WRITTEN = "SELECT 1 FROM hub.credential WHERE id = %s AND updated_at > %s"


def _own_login(key: str) -> tuple[str, str]:
    """The owner and the credential kind of the own subscription `key` names (`own_key`)."""
    family, owner = owned(key)
    return owner, FIRST_SUBSCRIPTION if family is None else f"{family}_subscription"


def _renewed_since(connection: Connection, key: str, since: datetime | str) -> bool:
    """The subscription record of the access `key` was written after `since` (`_before`; the owner's own record of the
    key's program, or the record of the organization the key names): the refused request may still have carried the
    token its renewal revoked, so the refusal is no fact about the record of now. A removed record has no write."""
    if key.startswith(OWN):
        owner, kind = _own_login(key)
        connection.execute(_OWNER_SHARED, (owner,))
        return connection.execute(_RENEWED, (owner, kind, since)).fetchone() is not None
    if RECORD_RE.fullmatch(key):
        return connection.execute(_WRITTEN, (key, since)).fetchone() is not None
    return False


_OBSERVED = (
    "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model, effect,"
    " at, received_at, retry_after, record_version) VALUES (%(id)s, %(session)s, %(seq)s, %(org)s, %(device)s, %(key)s,"
    " %(status)s, %(model)s, %(effect)s, %(at)s, %(now)s, %(retry_after)s, %(record_version)s)"
)
_LIMITED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, model, identity, at, until, org_id, session_id, device_id,"
    " created_at, reason) VALUES (%(id)s, %(key)s, %(kind)s, %(model)s,"
    " COALESCE((SELECT COALESCE(%(identity)s::text, version::text) FROM hub.credential WHERE id = %(record)s),"
    " (SELECT id::text FROM hub.credential WHERE owner_id = %(owner)s::uuid AND kind = %(login)s::text"
    " AND is_primary)), %(at)s, %(until)s, %(org)s, %(session)s, %(device)s, %(now)s, %(reason)s)"
)
"""A limit of a record carries the version the observation names (`record_version`), else the record's version now. A
block of an own subscription carries the ID of the record it was judged for (`OF_RECORD`): its key names the owner,
whose marked record may be another one later. A limit of a removed record or of another access carries none."""
_OPEN = (
    " AND o.at > COALESCE((SELECT max(x.at) FROM hub.access_observation x WHERE x.access_key = %(key)s"
    " AND x.status = 'success'), '-infinity')"
)
"""Only the observations after the last success of the access count."""
_STREAK = (
    "SELECT count(*) FROM hub.access_observation o WHERE o.access_key = %(key)s AND o.status = '429'"
    " AND o.effect IN ('deferred', 'counted') AND o.at > %(since)s" + _OPEN + " AND o.at > COALESCE((SELECT"
    " max(GREATEST(l.at, CASE WHEN l.ended_by = 'version' THEN l.ended_at END)) FROM hub.access_limit l"
    " WHERE l.access_key = %(key)s AND l.kind = 'exhausted'), '-infinity')"
)
"""The counted `429` after the newest mark of the access, or after the new version that ended a mark (`ended_by`
`version`, the time of its write read once the owner's principal is held, or the mark's `at` when that is later): the
former login's `429` make no streak of the new one."""


def _limit(
    connection: Connection,
    seen: Observed,
    kind: str,
    until: datetime | None,
    now: datetime,
    *,
    reason: str | None = None,
) -> None:
    key = seen.key
    assert key is not None  # only an access with a key is limited
    record = key if RECORD_RE.fullmatch(key) else None
    # a version only stamps a record that exists (the statement reads it from the record's row)
    named = None if seen.record_version is None else str(seen.record_version)
    own: tuple[str | None, str | None] = (None, None)
    if kind == BLOCKED and key.startswith(OWN):
        own = _own_login(key)
    values = {
        "owner": own[0],
        "login": own[1],
        "id": uuid7(int(now.timestamp() * 1000)),
        "key": key,
        "kind": kind,
        "model": seen.model if kind == REFUSED_MODEL else None,
        "record": record,
        "identity": named,
        "at": seen.at,
        "until": until,
        "org": seen.org,
        "session": seen.session,
        "device": seen.device,
        "now": now,
        "reason": reason,
    }
    connection.execute(_LIMITED, values)


def _marked(connection: Connection, key: str, at: datetime) -> bool:
    """The access is marked used up already at `at`."""
    return any(limit.kind == EXHAUSTED for limit in active(connection, [key], at).get(key, []))


def _streak(connection: Connection, seen: Observed) -> bool:
    """The counted `429` of the access make a streak (module docstring) and it is not marked used up already."""
    key = seen.key
    assert key is not None  # only an access with a key counts
    row = connection.execute(_STREAK, {"key": key, "since": seen.at - STREAK_WINDOW}).fetchone()
    assert row is not None  # an aggregate
    return int(row[0]) >= STREAK and not _marked(connection, key, seen.at)


def _wait(seen: Observed) -> timedelta | None:
    """The wait the provider asked for, at most `LONGEST_WAIT`; None when it named none."""
    return None if seen.retry_after is None else min(timedelta(seconds=seen.retry_after), LONGEST_WAIT)


def _long(seen: Observed) -> bool:
    """The provider asked for a wait longer than the streak window: the access is used up, not only crowded."""
    wait = _wait(seen)
    return wait is not None and wait > STREAK_WINDOW


def _long_wait(connection: Connection, seen: Observed) -> datetime | None:
    """The end of the provider's wait when it is longer than the streak window and the access is not marked used up
    already (module docstring), else None."""
    key, wait = seen.key, _wait(seen)
    assert key is not None  # only an access with a key counts
    if wait is None or not _long(seen) or _marked(connection, key, seen.at):
        return None
    return seen.at + wait


_FORMER_ENDS = (
    "SELECT 1 FROM hub.access_limit l WHERE l.kind = 'exhausted' AND l.at > %(since)s"
    " AND l.until BETWEEN %(from)s AND %(to)s AND l.access_key <> %(key)s AND l.access_key IN ("
    "SELECT "
    + ACCESS_KEY.format(key="p.chosen", order="p")
    + " FROM hub.access_decision p JOIN hub.session s ON s.id = p.session_id JOIN hub.device d ON d.id = s.device_id"
    + PROGRAM_JOIN
    + " WHERE p.session_id = %(session)s AND p.seq < %(seq)s AND p.applied) LIMIT 1"
)
"""An access the session ran on before is marked used up until about the end of a wait."""


def _late(connection: Connection, seen: Observed) -> bool:
    """A `429` within `GRACE` of an order that moved the session asks it to wait until the time its former access is
    marked used up to: the answer to a request that still carried that access, no fact about the new one."""
    wait = _wait(seen)
    if seen.status != RATE_LIMIT or wait is None or not _long(seen):
        return False
    until = seen.at + wait
    values = {
        "since": _before(seen.at, LONGEST_WAIT),
        "from": until - SAME_RESET,
        "to": until + SAME_RESET,
        "key": seen.key,
        "session": seen.session,
        "seq": seen.seq,
    }
    return connection.execute(_FORMER_ENDS, values).fetchone() is not None


def observe(connection: Connection, seen: Observed, now: datetime) -> list[str]:
    """Keep one observation and the limits it makes (module docstring); the kinds of those limits."""
    effect, until = _judge(seen, connection)
    values = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "session": seen.session,
        "seq": seen.seq,
        "org": seen.org,
        "device": seen.device,
        "key": seen.key,
        "status": seen.status,
        "model": seen.model,
        "effect": effect,
        "at": seen.at,
        "now": now,
        "retry_after": seen.retry_after,
        "record_version": seen.record_version,
    }
    connection.execute(_OBSERVED, values)
    made = [effect] if effect in (EXHAUSTED, BLOCKED, DEFERRED, REFUSED_MODEL) else []
    for kind in made:
        _limit(connection, seen, kind, until, now)
    if effect not in (DEFERRED, COUNTED):
        return made
    ends = _long_wait(connection, seen)
    if ends is not None:
        _limit(connection, seen, EXHAUSTED, ends, now, reason=RETRY_AFTER)
        made.append(EXHAUSTED)
    elif _streak(connection, seen):
        _limit(connection, seen, EXHAUSTED, seen.at + PROBE, now)
        made.append(EXHAUSTED)
    return made


_PLACED = (
    "SELECT a.seq, s.org_id, s.device_id, "
    + ACCESS_KEY.format(key="a.key", order="a")
    + " FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id JOIN hub.device d ON d.id = s.device_id"
    + PROGRAM_JOIN
    + " WHERE a.session_id = %s AND a.applied"
)
_OPEN_STREAK = (
    "SELECT 1 FROM hub.access_observation o WHERE o.access_key = %(key)s AND o.status = '429'"
    " AND o.effect IN ('deferred', 'counted') AND o.at > %(since)s" + _OPEN + " LIMIT 1"
)


def success(connection: Connection, session: UUID, now: datetime) -> bool:
    """An answered request of a session: it ends the open streak of the access the session runs on (module
    docstring); True when there was one."""
    row = connection.execute(_PLACED, (session,)).fetchone()
    if row is None or row[3] is None:
        return False
    seq, org, device, key = row
    if connection.execute(_OPEN_STREAK, {"key": key, "since": now - STREAK_WINDOW}).fetchone() is None:
        return False
    values = {
        "id": uuid7(int(now.timestamp() * 1000)),
        "session": session,
        "seq": seq,
        "org": org,
        "device": device,
        "key": key,
        "status": SUCCESS,
        "model": None,
        "effect": SUCCESS,
        "at": now,
        "now": now,
        "retry_after": None,
        "record_version": None,
    }
    connection.execute(_OBSERVED, values)
    return True


_SAME_LOGIN = "c.login_kept_version = c.version AND l.at >= c.login_at"
"""SQL over a limit `l` and a record `c` whose last write kept its login (`agent_hub.credentials.records.SAME_LOGIN`):
the limit is about the login the record holds now, whichever version it was made for."""
_LOGIN_AT = "CASE WHEN c.login_kept_version = c.version THEN c.login_at ELSE c.updated_at END"
"""`agent_hub.credentials.records.LOGIN_AT`, whose module imports this one on its way."""
_WORKS = (
    "UPDATE hub.access_limit l SET ended_at = %(at)s, ended_by = %(cause)s FROM hub.credential c"
    " WHERE l.access_key = %(key)s AND l.kind = 'blocked' AND l.ended_at IS NULL AND l.at < %(at)s"
    " AND c.id = %(record)s AND (l.identity = c.version::text OR (" + _SAME_LOGIN + ")) AND c.updated_at < %(at)s"
)
"""End the blocks of a record whose current version worked at `at` (module docstring, "A record that works again"):
made before `at`, of that version, which was written before `at`, or of an earlier version with the same login
(`_SAME_LOGIN`). Such a block holds no more, but its end is the fact that shows the login works
(`agent_hub.models.refused_login`)."""
OF_RECORD = "({limit}.access_key = {record} OR {limit}.identity = {record})"
"""SQL over a block `limit`: it is one of the record with the ID `record` (text). A block under the record's own key is;
one under the key of an own subscription is when it names the record (`_LIMITED`). One that names none - the hub before
2027-01-01 kept only the owner - is a block of no record: it holds until its end as any other, and proves nothing."""
_SHOWN_BY = f"('{ENDED_BY_READING}', '{ENDED_BY_SUCCESS}')"
"""The ends of a block that show that its login worked; a new version alone shows nothing."""
_CONFIRMED = (
    "SELECT f.at, f.ended FROM (SELECT e.at, max(e.ended) OVER (ORDER BY e.moment, e.at IS NOT NULL) AS ended"
    " FROM (SELECT NULL::timestamptz AS at, p.ended_at AS moment, p.ended_at AS ended"
    " FROM hub.access_limit p WHERE p.access_key = ANY({keys}) AND p.kind = 'blocked' AND "
    + OF_RECORD.replace("{limit}", "p")
    + f" AND p.ended_by IN {_SHOWN_BY}"
    " AND p.ended_at >= {login} UNION ALL SELECT b.at, o.decided_at, NULL FROM hub.access_limit b"
    " CROSS JOIN LATERAL (SELECT x.decided_at FROM hub.access_decision x WHERE x.session_id = b.session_id"
    " AND x.decided_at <= b.at ORDER BY x.decided_at DESC, x.seq DESC LIMIT 1) o"
    " WHERE b.access_key = ANY({keys}) AND b.kind = 'blocked' AND "
    + OF_RECORD.replace("{limit}", "b")
    + " AND b.at >= {login} AND {made}) e) f WHERE f.ended > f.at - %(within)s"
)
"""The confirmed blocks of `record` under the access keys `keys` since its login was written at `login`, those `made`
selects, ended or not (module docstring, "Confirmation"): a reading or an answered request ended an earlier block of the
login within `CONFIRMED_WITHIN` before it, and the refused session ran on an order made since that end. A block of
another record of the same owner is neither (`OF_RECORD`). The ends and the orders the blocks were made on are sorted
together, so each order finds the newest end before it in one pass: a long history is read once and not once per
block."""
_UNCONFIRMED = (
    " AND NOT EXISTS ("
    + _CONFIRMED.format(keys="ARRAY[l.access_key]", record="c.id::text", login=_LOGIN_AT, made="b.at < %(at)s")
    + ")"
)
"""Only while no block of the login that the record `c` holds is confirmed (`_CONFIRMED`): a confirmed one proves that
the provider refuses this login, whichever version of it the block `l` was made for and whichever order its session
ran on."""
_FOLLOW = (
    "WITH login AS MATERIALIZED (SELECT "
    + _LOGIN_AT
    + " AS written FROM hub.credential c WHERE c.id = %(record)s::uuid), proof AS MATERIALIZED ("
    + _CONFIRMED.format(
        keys="ARRAY[%(key)s::text]",
        record="%(record)s::text",
        login="(SELECT w.written FROM login w)",
        made="b.at <= %(now)s",
    )
    + " ORDER BY f.at DESC LIMIT 1), newest AS MATERIALIZED (SELECT max(n.ended_at) AS ended FROM hub.access_limit n"
    " WHERE n.access_key = %(key)s::text AND n.kind = 'blocked' AND "
    + OF_RECORD.format(limit="n", record="%(record)s::text")
    + f" AND n.ended_by IN {_SHOWN_BY} AND n.ended_at >= (SELECT w.written FROM login w))"
    " INSERT INTO hub.access_limit (id, access_key, kind, identity, at, ended_at, ended_by, org_id, session_id,"
    " device_id, created_at) SELECT gen_random_uuid(), %(to)s::text, 'blocked', %(named)s::text, l.at,"
    " COALESCE(l.ended_at, GREATEST(l.at, %(now)s)), COALESCE(l.ended_by, 'version'), l.org_id, l.session_id,"
    " l.device_id, l.created_at FROM hub.access_limit l WHERE l.access_key = %(key)s::text AND l.kind = 'blocked' AND "
    + OF_RECORD.format(limit="l", record="%(record)s::text")
    + " AND (l.at = (SELECT p.at FROM proof p) OR l.ended_at = (SELECT p.ended FROM proof p)"
    " OR l.ended_at = (SELECT n.ended FROM newest n)) AND NOT EXISTS (SELECT 1 FROM hub.access_limit k"
    " WHERE k.access_key = %(to)s::text AND k.kind = 'blocked' AND k.at = l.at AND k.session_id = l.session_id AND "
    + OF_RECORD.format(limit="k", record="%(record)s::text")
    + ")"
)
"""What the blocks of a record under `key` prove of the login it holds, kept once more under `to`: the newest confirmed
block with the end it followed, and the newest end a further block may follow. Each is ended there - a block that still
held ends with the move (`version`) -, so none holds for anybody and none is a proof of more than it was."""


def _follow(connection: Connection, key: str, to: str, record: UUID, now: datetime) -> None:
    """The record is limited under `to` instead of `key` from now on, with the same login: its blocks go on to prove
    there what they proved (`_FOLLOW`). A login the provider really refused stays the refused one, and a reading ends
    no later block of it, until a new login."""
    named = None if to == str(record) else str(record)
    values = {"key": key, "to": to, "record": str(record), "named": named, "now": now, "within": CONFIRMED_WITHIN}
    connection.execute(_FOLLOW, values)


def _works(connection: Connection, key: str, at: datetime, cause: str) -> int:
    """End the blocks of the record `key` whose current version worked at `at` (`_WORKS`) that are not confirmed
    (`_UNCONFIRMED`), with `cause`; the number ended."""
    query = _WORKS + _UNCONFIRMED
    values = {"at": at, "cause": cause, "key": key, "record": UUID(key), "within": CONFIRMED_WITHIN}
    return connection.execute(query, values).rowcount


_FREED = (
    "UPDATE hub.access_limit l SET ended_at = %(at)s, ended_by = %(cause)s WHERE l.access_key = %(key)s"
    " AND l.kind = 'exhausted' AND l.reason = 'retry_after' AND l.ended_at IS NULL AND l.at <= %(settled)s"
    " AND NOT %(unknown)s AND NOT EXISTS (SELECT 1 FROM unnest(%(full)s::timestamptz[]) AS f(resets)"
    " WHERE l.until IS NULL OR l.until NOT BETWEEN f.resets - %(same)s AND f.resets + %(same)s)"
)
"""End the marks of a provider's `retry_after` that a reading shows wrong (`frees`, in the database)."""


def read(
    connection: Connection, key: str, fetched: datetime, *, full: bool, windows: Sequence[datetime | None] = ()
) -> int:
    """A readable reading of the access `key` taken at `fetched` (module docstring): it ends the block of a record that
    is not confirmed and was made before it of the record's version written before it, the block of the owner's own
    subscription that is not confirmed and was made before it while the primary record's current version was written
    before it (`_OWN_WORKS`), when it shows the access used up (`full`) a streak mark made before it, and when it shows
    the access free a mark from a provider's `retry_after` made at least `SETTLED` before it: `windows` are the resets
    of its full windows (`full_until`), which without `full` are weeks of one model (`frees`). The number of limits it
    ended."""
    ended = 0
    if full:
        ended += connection.execute(
            "UPDATE hub.access_limit SET ended_at = %s, ended_by = %s WHERE access_key = %s AND kind = %s"
            " AND ended_at IS NULL AND at < %s",
            (fetched, ENDED_BY_READING, key, EXHAUSTED, fetched),
        ).rowcount
    else:
        freed = {
            "at": fetched,
            "cause": ENDED_BY_READING,
            "key": key,
            "settled": _before(fetched, SETTLED),
            "unknown": None in windows,
            "full": [resets for resets in windows if resets is not None],
            "same": SAME_RESET,
        }
        ended += connection.execute(_FREED, freed).rowcount
    if RECORD_RE.fullmatch(key):
        ended += _works(connection, key, fetched, ENDED_BY_READING)
    elif key.startswith(OWN):
        owner, kind = _own_login(key)
        values = {
            "at": fetched,
            "cause": ENDED_BY_READING,
            "key": key,
            "owner": owner,
            "kind": kind,
            "within": CONFIRMED_WITHIN,
        }
        ended += connection.execute(_OWN_WORKS, values).rowcount
    return ended


_OWN_WORKS = (
    "UPDATE hub.access_limit l SET ended_at = %(at)s, ended_by = CASE WHEN l.identity <> c.id::text"
    " THEN 'version' ELSE %(cause)s::text END FROM hub.credential c"
    " WHERE l.access_key = %(key)s AND l.kind = 'blocked' AND l.ended_at IS NULL AND l.at < %(at)s"
    " AND c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.is_primary AND c.updated_at < %(at)s" + _UNCONFIRMED
)
"""End the blocks of the owner's own subscription whose primary record's current version worked at `at` (a readable
reading of it, `read`): made before `at`, while that version was written before `at`. The usage endpoint accepted the
token of the current version, so a block made of one wrong `401`/`403` keeps no session of the owner away beyond the
next reading - since the amendment of 2026-12-16 of ADR-818 section 2 the block counts for every session.

The key names the owner, the block the record it was made for. A block of a former marked record proves nothing of the
present one (`OF_RECORD`): it never confirms one of it, and the reading ends it as a limit of a login that is gone
(`version`), which shows nothing of that other login. One that names no record ends with the reading as well.

Only a block that is not confirmed, by the rule of a record of the organization (`_UNCONFIRMED`, "Bounded flapping" of
the module docstring): a block made within `CONFIRMED_WITHIN` after a reading ended an earlier block of the same login
(`_LOGIN_AT`; no answered request ends an own block, `worked` reads records only) is confirmed when the refused
session ran on an order the hub made since that end, and only the next version (`renewed`) ends it; one that keeps the
login leaves the refusal proven (`doubted`). A session on an older order may still hold a token a renewal revoked, so
its refusal makes an ordinary block that the next reading ends. The own key has no probation (`probation` reads
records only), so an own subscription whose usage endpoint answers while its requests are refused costs, per version
and 24 hours, one round: every session placed on it between the end by a reading and the first refusal of such a
session, which confirms the block - not one round after every reading (Review 2 of #1426)."""


_DOUBTED = (
    "SELECT EXISTS ("
    + _CONFIRMED.format(
        keys="%(keys)s", record="%(record)s::text", login="%(login)s", made="(%(later)s OR b.at < %(at)s)"
    )
    + ") OR %(later)s AND EXISTS (SELECT 1 FROM hub.access_limit l WHERE l.access_key = ANY(%(keys)s) AND "
    + OF_RECORD.format(limit="l", record="%(record)s::text")
    + " AND l.kind = 'blocked' AND l.at >= GREATEST(%(login)s, %(at)s))"
)


def doubted(
    connection: Connection, keys: Sequence[str], record: UUID, login: datetime, *, at: datetime, later: bool
) -> bool:
    """A fact at `at` - a readable reading, or the end of a block by one or by an answered request - does not show that
    the login of `record`, written at `login`, works: a block of the record under `keys` since then, ended or not, is
    confirmed (`_CONFIRMED`) - a later one that is not proves nothing else - or, with `later`, one was made after the
    fact. Without `later` the blocks after it are left out."""
    values = {
        "keys": list(keys),
        "record": str(record),
        "login": login,
        "at": at,
        "later": later,
        "within": CONFIRMED_WITHIN,
    }
    row = connection.execute(_DOUBTED, values).fetchone()
    return row is not None and bool(row[0])


_BLOCKS_RECORD = (
    "SELECT 1"
    + _HOLDING
    + " AND l.kind = 'blocked' AND (l.identity IS NULL OR "
    + OF_RECORD.format(limit="l", record="%(holder)s::text")
    + ") LIMIT 1"
)


def blocks_record(connection: Connection, keys: Iterable[str], record: UUID, now: datetime) -> bool:
    """A `blocked` limit of `record` holds under `keys`, the keys it is limited under now: never one of another record
    its owner had marked before (`OF_RECORD`); one that names no record counts as one of the key."""
    values = {"keys": sorted(set(keys)), "now": now, "record": RECORD_RE.pattern, "holder": str(record)}
    return connection.execute(_BLOCKS_RECORD, values).fetchone() is not None


_IN_EFFECT = (
    "SELECT seq, org_id, device_id, chosen, applied FROM hub.access_decision WHERE session_id = %s"
    " AND decided_at <= %s ORDER BY decided_at DESC, seq DESC LIMIT 1"
)
"""The order of a session in effect at a time: the newest the hub made for it up to then."""
_PROBATION = (
    "SELECT l.access_key, max(l.ended_at) FROM hub.access_limit l JOIN hub.credential c"
    " ON c.id = CASE WHEN l.access_key ~ %(record)s THEN l.access_key::uuid END"
    " WHERE l.access_key = ANY(%(keys)b) AND l.kind = 'blocked' AND l.ended_by IS NOT NULL"
    " AND l.identity = c.version::text AND l.ended_at > %(now)s - %(within)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.access_observation o WHERE o.access_key = l.access_key"
    " AND o.status = 'success' AND o.at > l.ended_at) GROUP BY l.access_key"
)


def probation(connection: Connection, keys: Iterable[str], now: datetime) -> dict[str, datetime]:
    """The records among `keys` on probation at `now` (module docstring, "Bounded flapping"), each with the time the
    newest end of one of its blocks that counts: a block of the record's current version, ended by a reading or an
    answered request within `CONFIRMED_WITHIN` before `now`, with no answered request on the record after that end.
    A later block needs no clause of its own: while it holds the record is `blocked` (which wins over a deferral), and
    once a reading or an answered request ended it, its end is the newer one; a block of an older version is no fact
    about the current one."""
    return probation_sent(connection, keys, now)()


def probation_sent(connection: Connection, keys: Iterable[str], now: datetime) -> Callable[[], dict[str, datetime]]:
    """`probation` in two steps, as `rate_limited_sent`: its statement is sent now, the call of the result reads it."""
    wanted = sorted({key for key in keys if RECORD_RE.fullmatch(key)})
    if not wanted:
        return dict
    values = {"keys": wanted, "now": now, "within": CONFIRMED_WITHIN, "record": RECORD_RE.pattern}
    answer = connection.execute(_PROBATION, values)
    return lambda: {row[0]: row[1] for row in answer.fetchall()}


def _proven(
    connection: Connection, key: str, session: UUID, order: tuple[Any, ...], at: datetime, *, now: datetime
) -> bool:
    """Keep an answered request made at `at` after the end that put a record on probation as a row `success`
    received at the hub's time `now` (it ends the probation); True when it did. The request that ended the block is
    made at that end and ends no probation. `order` is the session's order in effect at `at`."""
    since = probation(connection, [key], at).get(key)
    if since is None or at <= since:
        return False
    values = {
        "id": uuid7(int(at.timestamp() * 1000)),
        "session": session,
        "seq": order[0],
        "org": order[1],
        "device": order[2],
        "key": key,
        "status": SUCCESS,
        "model": None,
        "effect": SUCCESS,
        "at": at,
        "now": now,
        "retry_after": None,
        "record_version": None,
    }
    connection.execute(_OBSERVED, values)
    return True


def worked(connection: Connection, session: UUID, at: datetime, record: str | None, *, now: datetime) -> str | None:
    """An answered request of a session made at `at` on the record `record` (the item's `subscription_id`; None: the
    access the session runs on now), received at the hub's time `now`, ends the blocks of that record of the
    organization that its current version shows wrong and are not confirmed, or else its probation (module
    docstring, "A record that works again", "Bounded flapping") - only while the session's order in effect at `at`
    named the record and was carried out. The access key whose blocks or probation ended, None when nothing did."""
    key = record
    if key is None:
        row = connection.execute(_PLACED, (session,)).fetchone()
        key = None if row is None else row[3]
    if key is None or not RECORD_RE.fullmatch(key):
        return None
    order = connection.execute(_IN_EFFECT, (session, at)).fetchone()
    if order is None or order[3] != key or not order[4]:
        return None
    ended = _works(connection, key, at, ENDED_BY_SUCCESS)
    return key if _proven(connection, key, session, order, at, now=now) or ended else None


_SESSIONS = (
    "SELECT a.session_id FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " JOIN hub.device d ON d.id = s.device_id" + PROGRAM_JOIN + " WHERE a.session_id = ANY(ARRAY("
    "SELECT x.session_id FROM hub.session_access x WHERE x.key = ANY(%(keys)s) AND x.key IS NOT NULL AND x.applied"
    " UNION SELECT l.id FROM hub.session l WHERE l.state NOT IN ('stopped', 'failed')"
    " AND (l.owner_id::text = ANY(%(owners)s) OR l.device_id::text = ANY(%(devices)s))))"
    " AND a.applied AND s.state NOT IN ('stopped', 'failed')"
    " AND (NOT %(waiting)s OR a.wait IS NOT NULL) AND "
    + ACCESS_KEY.format(key="a.key", order="a")
    + " = ANY(%(keys)s) ORDER BY a.session_id"
)
"""The live sessions on some accesses (`sessions_on`). The keys name the only sessions whose order can match
(`ACCESS_KEY`): an order whose own key is one of them (`session_access_placed`), and a live session of an owner an own
key names (`own:<owner>`, `own:<family>:<owner>`) or on a device a key of DFX access names (`dfxkey:<device>`)
(`session_live`); only their orders are read, by their primary key, and the full condition decides as before, so
the rows are the same. With the join alone the planner hashed every order ever kept (one row per session, ended ones
included: 300,000 at the volume of `tests/platform/hub/models/test_program_limits_timing.py`, 10 to 20 ms, about
100 ms with a cold cache) against the live sessions - the most of the cost of an observation that makes a limit
(`agent_hub.models.outbox.access_observation`)."""


LIMIT_KEY = (
    "COALESCE("
    + ACCESS_KEY
    + ", CASE {order}.kind WHEN 'api_key' THEN 'apikey:' || COALESCE("
    + PROGRAM_FAMILY
    + ", '') || s.owner_id::text WHEN 'platform' THEN 'platform:' || s.device_id::text END)"
)
"""The key the limits of an access order are kept under (`ACCESS_KEY`, its placeholders): its access key, and for
an access that cannot run out the key of its refusals (`own_api_key` - with the family of a further program, as
`own_key` -, `platform_key`)."""
_REFUSED_ORDER = (
    "SELECT "
    + LIMIT_KEY.format(key="o.chosen", order="o")
    + " FROM hub.access_decision o JOIN hub.session s ON s.id = o.session_id JOIN hub.device d ON d.id = s.device_id"
    + PROGRAM_JOIN
    + " WHERE o.session_id = %s AND o.seq = %s"
)
_REFUSED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, reason, identity, at, until, org_id, session_id, device_id,"
    " created_at) VALUES (%(id)s, %(key)s, 'runner_refused', %(reason)s,"
    " (SELECT version::text FROM hub.credential WHERE id = %(record)s), %(now)s, %(until)s, %(org)s, %(session)s,"
    " %(device)s, %(now)s)"
)


def refuse(connection: Connection, refused: Refused, now: datetime) -> bool:
    """Keep that the runner of a device refused the order `seq` of a session (module docstring: the runner's own
    check): the access the order names is no access on that device until `now + RUNNER_REFUSED_TIME`, for a record
    only while its version is the refused one. False for an order the hub never made; an order without an access
    (it named none) and one that names a token file, which is no access any more, make no limit."""
    row = connection.execute(_REFUSED_ORDER, (refused.session, refused.seq)).fetchone()
    if row is None:
        return False
    key = row[0]
    if key is not None and not key.startswith(OPERATOR):
        values = {
            "id": uuid7(int(now.timestamp() * 1000)),
            "key": key,
            "reason": refused.reason,
            "record": key if RECORD_RE.fullmatch(key) else None,
            "now": now,
            "until": now + RUNNER_REFUSED_TIME,
            "org": refused.org,
            "session": refused.session,
            "device": refused.device,
        }
        connection.execute(_REFUSED, values)
    return True


def refused(
    connection: Connection, key: str, device: UUID, now: datetime, session: UUID | None = None
) -> datetime | None:
    """Until when the runner of `device` refused the access `key` for `session` (the latest end; a refusal always has
    one; `refuses`), None while it did not."""
    return refused_by(active(connection, [key], now).get(key, []), {device}, now, session)


def refused_by(
    held: Iterable[Limit], devices: AbstractSet[UUID], now: datetime, session: UUID | None = None
) -> datetime | None:
    """`refused` from the limits of one access that hold at `now` (`active`), for a caller that reads them anyway: the
    latest end of a refusal by the runner of one of `devices` (the session's own device) that holds for `session`
    (`refuses`)."""
    ends = [limit.until or now + RUNNER_REFUSED_TIME for limit in held if refuses(limit, devices, session)]
    return max(ends, default=None)


_UNSERVED = (
    "SELECT 1 FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " WHERE a.kind IS NULL AND s.state NOT IN ('stopped', 'failed') LIMIT 1"
)
"""The orders without an access are read from the partial index `session_access_unserved` (hub migration
`20261217172331_quota_push_indexes`), which holds only them: without it the read walked every order ever kept
(one per session, ended ones included: 300,000 at the volume of `test_program_limits_timing.py`) to find that none is
unserved, on every quota push that ends a limit (ADR-1191)."""


def unserved(connection: Connection) -> bool:
    """A live session has an order without an access. Such an order is no placement and names no access key
    (`ACCESS_KEY`), so `sessions_on` and `undecided` never find its session: the periodic job and the occasions of a
    record and of a reading ask for it by its organization (`agent_hub.models.occasions`)."""
    return connection.execute(_UNSERVED).fetchone() is not None


def sessions_on(connection: Connection, keys: Iterable[str], *, waiting: bool = False) -> list[UUID]:
    """The live sessions whose order a runner carried out names one of the accesses `keys`, by ID; with `waiting`
    only those that wait on it."""
    wanted = sorted(set(keys))
    if not wanted:
        return []
    rows = connection.execute(_SESSIONS, sessions_values(wanted, waiting=waiting)).fetchall()
    return [UUID(str(row[0])) for row in rows]


def sessions_values(keys: Iterable[str], *, waiting: bool = False) -> dict[str, Any]:
    """The parameters of `_SESSIONS` for the accesses `keys`: the keys, `waiting`, and the owners and devices the keys
    of `ACCESS_KEY` without a key of the order name (`own:[<family>:]<owner>`, `dfxkey:<device>`)."""
    wanted = sorted(set(keys))
    return {
        "keys": wanted,
        "waiting": waiting,
        "owners": [key.rsplit(":", 1)[1] for key in wanted if key.startswith(OWN)],
        "devices": [key.removeprefix(DFX_KEY) for key in wanted if key.startswith(DFX_KEY)],
    }


_UNDECIDED = (
    "SELECT a.session_id FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
    " JOIN hub.device d ON d.id = s.device_id"
    + PROGRAM_JOIN
    + " WHERE a.applied AND s.state NOT IN ('stopped', 'failed')"
    " AND EXISTS (SELECT 1 FROM hub.access_limit l WHERE l.access_key = "
    + LIMIT_KEY.format(key="a.key", order="a")
    + " AND l.ended_at IS NULL AND l.kind <> 'deferred' AND (l.kind <> 'runner_refused' OR l.device_id = s.device_id)"
    " AND (l.reason IS DISTINCT FROM '" + MODEL_NOT_SERVED + "' OR l.session_id = a.session_id)"
    " AND l.created_at >= a.decided_at AND l.at <= %(now)s"
    " AND (l.until IS NULL OR l.until > %(now)s)) ORDER BY a.session_id"
)
"""Each live session probes only the limits that can still hold (`ended_at IS NULL`, no deferral): the partial index
`access_limit_open` (hub migration `20261215134311_session_live`) holds exactly those, not every limit ever kept."""


def undecided(connection: Connection, now: datetime) -> list[UUID]:
    """The live sessions whose order a runner carried out names an access with a limit that holds at `now` and is
    not older than that order: the limit of an observation (not a deferral, which moves no session) or the refusal
    of the runner of the session's device (a refusal of a model: only for the session it refused, `refuses`), kept
    since the hub last made an order for the session. The decision that
    follows such a fact is made after the push that stored it (`agent_hub.models.outbox`) and may have failed; the
    periodic job asks for these sessions (`agent_hub.models.occasions.review`). A session whose decision was made
    and kept its order is found as well while the limit holds: it is looked at again, which changes nothing."""
    return [UUID(str(row[0])) for row in connection.execute(_UNDECIDED, {"now": now}).fetchall()]
