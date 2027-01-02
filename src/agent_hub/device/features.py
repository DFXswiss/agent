"""Capabilities a runner announces on its live channel (ADR-060 decision 6).

The runner sends the header `Agent-Features: <feature>[,<feature>...]` with the signed upgrade request of
`GET /v1/device/ws` (a header, not a query parameter: an older hub refuses unknown query parameters but ignores unknown
headers; the header is not signed, and a device that lies about it only harms itself). The hub replaces
`device.features` with the announced set on every connection, so a runner that was downgraded loses its features
again. Unknown or malformed tokens are dropped.

`log.admit`: the runner verifies membership logs with `admit` entries (and the platform log with `user_certify`). The
hub refuses an `admit` batch while an active device of the org has not announced it (`outdated_devices`,
`409 peer_outdated`), and a `device_assign` of such a device into an org whose log already holds an `admit`.

`log.org_assign` and `vm.choice` (ADR-075): the runner verifies assignments to the whole organization (the hub refuses
them while an active device of the org has not announced it, `agent_hub.orgs.append`) and chooses the VM of each
session itself (the hub then takes `session.vm_id` from the session transitions only).

`github.identities`: the runner applies GitHub identity choices and defaults (ADR-078 section 3). The hub refuses to
store a task or session choice or a default while an active device assigned to a workgroup of the org has not
announced it (`agent_hub.github.identities.require_feature`, `409 peer_outdated`).

`github.enablement` (ADR-113): the runner uses a company GitHub account only in the workgroups it is enabled for
(`github_enablement` of the device state) and never in a private organization. The hub refuses to store a non-empty
enablement while an active device assigned to a workgroup of the org has not announced it (`409 peer_outdated`).

`github.app` (ADR-681): the runner uses a company record that holds a GitHub App (installation tokens, commits GitHub
signs). The hub refuses to store a company record with `app` while an active device assigned to a workgroup of the org
has not announced it (`409 peer_outdated`), so an old runner never holds a record it cannot use.

`log.platform_join` (ADR-471, E-50): the runner verifies the `device_assign_org` a platform device signs for itself
and, on a platform device, joins every organization of `platform_join` in `GET /v1/device/state`. The hub refuses a
batch with such an entry, and a batch that adds a device to an org whose log holds one, while an active device of the
org has not announced it (`409 peer_outdated`, `agent_hub.orgs.append`), and offers a device only organizations whose
devices all announced it (`agent_hub.platformjoin.store`).

`log.policy` (ADR-079): the runner verifies the platform-log entries `platform_policy` and `org_operator_subscriptions`
and the platform role `operator` (the hub refuses to append them while an active platform device has not announced it,
`agent_hub.platform.log`).

`agent.profiles` (KOR-51, ADR-094 section 3): the runner enforces rights profiles (operation types, the work VM and
browser tools, the reach of reads) from the section `agent_profiles` of the device state. The hub refuses to assign a
profile to a task while an active device assigned to a workgroup of the org has not announced it
(`agent_hub.profiles.routes`, `409 peer_outdated`).
`log.support` (ADR-096): the runner verifies the membership-log entries `support_grant`/`support_revoke` and the
platform role `support` (the hub refuses to append them while an active device - of the org, or for the platform log
of any kind - has not announced it: an older runner would stop at the unknown type or value).

`log.agents_alongside` (ADR-432): the runner verifies agents added `alongside` (several agents per user). The hub
refuses a batch with such an entry while an active device of the org has not announced it, and a batch that adds a
device (other than by its own `accept`) to an org whose log already holds one (`agent_hub.orgs.append`,
`409 peer_outdated`): an older runner would stop at the unknown member.

`log.trust` (ADR-082 section 9.1 as amended): the runner verifies the membership-log entry `trust` (a user's explicit
confirmation of its membership); the hub refuses to append it while an active device of the org has not announced it,
like `log.support`.

`log.agent_access` (ADR-4880): the runner verifies the kind of access of an agent: `access` beside `alongside` with its
certificate `v: 3`, and the entry `agent_access`. The hub refuses a batch with one while an active device of the org has
not announced it, and a batch that adds a device (other than by its own `accept`) to an org whose log holds one
(`agent_hub.orgs.append`, `409 peer_outdated`); a client signs the older certificate as long as a device lacks it.

`log.agent_chain` (ADR-5003): the runner verifies an agent another agent of the same user confirmed: `chain` beside
`access` with its certificate `v: 4`. The hub refuses entries with one under the same two conditions.

`platform.analysis` (KOR-53, ADR-097 section 2): the runner answers the read tools `get_usage`, `list_audit`,
`list_workgroup_operations` and `get_metrics` from the device routes of the workgroup. The hub creates an analysis task
only while every active device assigned to a workgroup of the org has announced it and `agent.profiles`
(`agent_hub.analysis.request`, `409 peer_outdated`).

`task.model` (KONZEPT E-65, ADR-641 section 2): the runner reads `model_required` of a session in the device state and
runs the task's model as a required model (never the access default instead). The hub places, moves and resumes a
task whose model is chosen only on a device that announced it, and the task waits `device_outdated` while none does
(`agent_hub.scheduler.load.with_model`; ADR-641 section 2 as amended 2026-12-12: before, one such device made the hub
refuse every chosen model of the org with `409 peer_outdated`).

`login.cli_missing`: the runner's login program (`LOGIN_ARGV`, default `claude setup-token`) is not found in its
`PATH`; it is announced instead of `subscriptions` and `subscriptions.parallel`, and the hub chooses no such device for
a subscription login (`agent_hub.requests.purposes.can`).

`prompt.withdraw` (KOR-46, ADR-083 section 3): the runner withdraws a pending prompt listed in `prompt_queue.withdrawn`
of `GET /v1/device/state` and reports `session.prompt_withdrawn`. The hub refuses to request a withdrawal from a device
that has not announced it (`409 peer_outdated`).

`child.program` (ADR-1027 section 6): the runner reads `child_program` of the registration answer of a
`subagent.request` and starts a child it keeps with that agent program. The hub leaves a child of another program than
the first one on its parent's device only when that device announced it
(`agent_hub.operations.placement.parent_starts`): an older runner refuses the unknown field, and
without it would start the first program.

`model.access_order` (KONZEPT E-73, ADR-818 sections 5 and 7): the runner carries out the access order of a session
(`sessions[].access` of `GET /v1/device/state`, `child_access` of the registration answer of `subagent.request`) and
chooses no model access itself. The hub records an order as applied - a placement that counts for the next choice -
only for a device that announced it, decides again for the live sessions of a device that announces it for the first
time (`agent_hub.models.access.adopt`), and answers `child_access` only to such a device (the parser of an older
runner refuses unknown fields of that answer). With `child_access` such a runner takes `child_model`, the model the
hub decided the child's access for; so the hub denies a `subagent.request` whose child would take its task owner's
setting for subagents (ADR-1032 section 6) while the requesting device has not announced it (`model_not_allowed`,
`agent_hub.operations.children.child_device`) and places such a child only on a device that announced it
(`agent_hub.operations.placement.device_for`), as for a task's model and `task.model`: an older runner would start the
child on another model.

`ci.placed_check`, `ci.central_build` and `ci.measuring`: the CI VMs a device hosts for the hub (ML-20, ADR-538 section
4c, ADR-2852; `agent_hub.ciplace.store.FEATURE`, `agent_hub.centralbuilds.store.DEVICE_FEATURE`,
`agent_hub.measuring.place.FEATURE`). Every runner device of the platform announces them (ADR-1316 P11b, KONZEPT E-78);
the hub chooses among them by room. An older runner announces them only with a CI area, and `ci.checks` beside them,
which no choice of the hub reads.

`telegram` (ADR-706): the runner has the Telegram bridge of the hosted orchestrator and handles `telegram.link`. The
hub refuses a `telegram.link` to a device that has not announced it (`agent_hub.requests.store`, `409 peer_outdated`
with the device): an older runner answers it `upstream_error` at once and never checks the bot (production 2026-12-10).

`orchestrator.lookups` (ADR-912): the runner takes the hosted orchestrator by the profile name the hub sends and maps
the browser tools that act in a page to the right `browser.input`. The hub sends the built-in `orchestrator` with its
read-only lookups only to such a device and without them to any other (`agent_hub.profiles.device_state.for_device`),
whose older test ("the name and no operation type") would otherwise no longer find the hosted orchestrator.

`profile.tools` (rule E-76, ADR-1012 section 2): the runner reads what a device applies to a session beyond the types
of its profile - `withheld_tools`, `brief` and `children_at_hub` of `contracts/common.json#/$defs/device_agent_profile`
- and hands the first two to a guest that knows them. The hub adds them to a profile of the device state and of
`child_profile` only for such a device (`agent_hub.profiles.device_state.device_json`): the parser of an older runner
refuses unknown fields of a profile.

`vm.cpus` (ADR-1085): the runner reads `child_vm_cpus` of the registration answer of `subagent.request`, the size of a
new VM of the child before the next device state lists it, and starts no VM of a size the hub did not name. The hub
answers the field only to such a device (`agent_hub.operations.register`): the parser of an older runner refuses
unknown fields of that answer.

`review.once` (ADR-1145 as amended 2026-12-15): the runner names `review_once` in the registration of every type that
can write a review comment (`github.comment`, `web.request`). The hub refuses such a registration without the facts
(`params_invalid`, fail closed) only from a device that announced it (`agent_hub.operations.reviews.refusal`): a
runner older than ADR-1145 sends no facts, and its comments pass as before ADR-1145, so the hub may be released before
the runners (the production incident of 2026-12-15: every comment of such a runner was refused).

`agent.codex-app-server` and `agent.antigravity-cli` (ADR-1027 section 6): the device runs the agent program in its
guests - announced only with an attested golden that contains the program. The hub places a session of a task pinned
to such a program only on a device that announced the program's feature, on every path that places one
(`agent_hub.agents.combinations.RUNTIME_FEATURES`, `agent_hub.scheduler.load.with_runtime`); without one the session
waits with `combination_unavailable` (`device_runtime`). No device is asked for them while the switch `multi_agent` is
off.

`login.program` (the owner decision of 2026-12-14): the runner runs the second agent program's subscription login
`program.login` - its login area handles the kind and the program's device-code login command resolves exactly as the
login starts it: the absolute path of the pinned build the installation puts on the host, fixed in the runner's code
(no device setting), and only where the first program's login is offered too (`PROGRAM_LOGIN`). The hub offers the
purpose `program_login` only to such a device and stores a `program.login` only for it (`409 peer_outdated` with that
device otherwise), a central executor included.

`login.program_options` (the owner's order of 2026-12-27): that login takes every option of the first program's - the
automatic login with a mailbox, the registration, the check for humans and its screen (`PROGRAM_OPTIONS`). The hub
offers the purposes `program_parallel` and `program_screen` only to a device that announced `login.program` as well.

`github.release_review` (ADR-1821 section 7): the runner submits the GitHub approval of a release through the approving
person's own connected account (`RELEASE_REVIEW`). The hub offers the purpose `release_review` only to a central
executor that announced it.

`github.person_act` (ADR-3726): the runner writes an act of a person on GitHub through that person's own connected
account (`PERSON_ACT`). The hub offers the purpose `person_act` only to a central executor that announced it.
`github.person_act_agent` (ADR-4749): it takes one the person's agent with full access signed (`PERSON_ACT_AGENT`).

`capacity.move` (ADR-1284 decision 6): the runner takes part in the moves of ADR-631 - `child_elsewhere`, the release
requests of `capacity_move` and the claims of `outside_claims` (`CAPACITY_MOVE`). The hub uses them only with devices
that announced it; a device without it keeps the behaviour it had before.

`subagent.retry` (the owner's order of 2026-12-15): the runner follows the hub's next attempt of a subagent a device
refused for lack of capacity (`SUBAGENT_RETRY`, `agent_hub.sessions.child_retry`). For a parent whose device has not
announced it a refused child ends as before.

`model.admin_private` (ADR-1907): the runner admits an order of a session of an admin's private organization on a
subscription of an organization its owner is an active admin of (`ADMIN_PRIVATE`). While the switch
`admin_private_accesses` is on, the hub places such a session on such a subscription only on a device that announced
it; a device without it gets the orders it got before.

`model.program_records` (ADR-1882): the runner keeps an organization's subscriptions of the second agent program by
their record ID and opens each of them (`PROGRAM_RECORDS`). The hub orders a further one only on such a device, and
stores a `program.login` that names one of them only for such a device; every other device gets the organization's
primary record and logs that one in, as before.

`wait.self_pull` (ADR-1191): the runner asks for its own pull wherever it waits for one, so the hub leaves out the
`events` hint of a kind no device waits for (`agent_hub.events.notify.HINTED_KINDS`) for a connection that announced it
(`SELF_PULL`); a device without it gets every hint as before.

`loki.pending` (ADR-1191, ADR-775): the runner takes the answer `pending` of `POST /v1/device/loki/query` and asks again
(`LOKI_PENDING`); the hub answers it only to such a device, and the request of a device without it waits for the log
store as before.

`log.capacity` (contracts/changes/VM-SLOTS.md): the runner verifies a `device_certify` of the platform log whose
capacity has the three counters alone (`LOG_CAPACITY`). The hub refuses to append one while an active device of any
kind has not announced it (`agent_hub.platform.log`, `409 peer_outdated`): an older runner would stop at that entry
and miss every later decertification.

`work.placed` (ML-18, contracts/changes/ML-18-ANNOUNCED.md): the runner holds a work VM the hub placed on another device
and serves one placed on itself (`WORK_PLACED`). While the switch `work_vm_anywhere` is on, the hub places a work start
only of such a caller and only on such a device; every other runner keeps today's answers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

import psycopg

from agent_hub.device import row as device_row

Connection = psycopg.Connection[Any]
HEADER = "agent-features"
LOG_ADMIT = "log.admit"
LOG_ORG_ASSIGN = "log.org_assign"
"""The runner verifies `device_assign_org` / `device_unassign_org` (ADR-075 section 5)."""
LOG_PLATFORM_JOIN = "log.platform_join"
"""The runner verifies a platform device's own `device_assign_org` (ADR-471) and joins organizations by itself."""
LOG_POLICY = "log.policy"
"""The runner verifies the platform log with `platform_policy`, `org_operator_subscriptions` and the role `operator`
(ADR-079)."""
LOG_SUPPORT = "log.support"
"""The runner verifies the support release (ADR-096): `support_grant`/`support_revoke` and the role `support`."""
LOG_AGENTS_ALONGSIDE = "log.agents_alongside"
"""The runner verifies `agent_add` and the `agent` member with `alongside: true` (ADR-432)."""
LOG_AGENT_ACCESS = "log.agent_access"
"""The runner verifies the kind of access of an agent (ADR-4880): `access` of the certificate `v: 3` and the entry
`agent_access`."""
LOG_AGENT_CHAIN = "log.agent_chain"
"""The runner verifies an agent another agent of the same user confirmed (ADR-5003): `chain` beside the certificate
`v: 4`."""
LOG_CAPACITY = "log.capacity"
"""The runner verifies a `device_certify` with a capacity of three counters (contracts/changes/VM-SLOTS.md)."""
LOG_TRUST = "log.trust"
"""The runner verifies `trust` and the consent it gives (ADR-082 section 9.1 as amended)."""
VM_CHOICE = "vm.choice"
"""The runner chooses the VM of each session and names it in `session_transition` (ADR-075 section 4)."""
GITHUB_IDENTITIES = "github.identities"
GITHUB_ENABLEMENT = "github.enablement"
"""The runner applies the enablement of company GitHub accounts per workgroup and the private organization (ADR-113)."""
GITHUB_APP = "github.app"
"""The runner uses a company record that holds a GitHub App (ADR-681)."""
PROMPT_WITHDRAW = "prompt.withdraw"
AGENT_PROFILES = "agent.profiles"
PLATFORM_ANALYSIS = "platform.analysis"
TASK_MODEL = "task.model"
"""The runner runs a task's model as a required model (`model_required`, ADR-641 section 2)."""
TELEGRAM = "telegram"
"""The runner has the Telegram bridge and handles `telegram.link` (ADR-706)."""
MODEL_ACCESS_ORDER = "model.access_order"
"""The runner obeys the access order of a session and chooses no model access itself (ADR-818 section 5)."""
ORCHESTRATOR_LOOKUPS = "orchestrator.lookups"
"""The runner knows the hosted orchestrator's read-only lookups and the right `browser.input` (ADR-912)."""
PROFILE_TOOLS = "profile.tools"
"""The runner reads `withheld_tools`, `brief` and `children_at_hub` of a profile (rule E-76, ADR-1012 section 2)."""
AGENT_CODEX = "agent.codex-app-server"
"""The device runs the program `codex-app-server` (ADR-1027 section 6)."""
AGENT_ANTIGRAVITY = "agent.antigravity-cli"
"""The device runs the program `antigravity-cli` (ADR-1027 section 6)."""
MAC_BOOKING = "mac.booking"
"""The runner carries out the hub's booking order of a dedicated Mac (`mac_booking` of the registration answer of
`mac.request` and `mac.release`, the section `mac_bookings` of the device state, ADR-1106): the hub answers the order
only to such a device, whose parser takes the field."""
MAC_REFUSAL = "mac.refusal"
"""The runner reads `mac_booking_refused` of a registration answer (contracts/changes/MAC-BOOKING-REFUSED.md): the hub
names which of its two refusals `workvm_unavailable` of a `mac.request` it is (`pending` or `elsewhere`,
`agent_hub.macbooking.registration.refused_field`) only to such a device, whose parser takes the field; an older
runner's parser refuses it, so it reads the neutral reason of the code as before."""
CHILD_REFUSAL = "child.refusal"
"""The runner reads `child_refused` of a registration answer (contracts/changes/CHILD-REFUSED.md): the hub names why it
refused a `subagent.request` and what is allowed (`agent_hub.operations.child_refusal`) only to such a device, whose
parser takes the field; an older runner's parser refuses it, so it reads the neutral reason of the code as before."""
RERUN_HEAVY = "rerun.heavy"
"""The runner reads the reason `heavy_workflow` of a refused `github.rerun` (contracts/changes/RERUN-HEAVY.md): the hub
names it (`agent_hub.operations.rerun.answered`) only to such a device; an older runner's parser refuses a reason it
does not know, so it gets the same refusal without one and reads the general sentence."""
HOLD_FILES = "hold.files"
"""The runner has a text for the reasons of auto-merge about the changed files of a head, `rules_mixed`,
`rules_release` and `files_unread` (ADR-4767): the hub tells them (`agent_hub.automerge.store.FILE_HOLDS`) only to such
a device. An older runner drops a waiting reason it has no text for, so the hub keeps the notice untold for it."""
CHECKS_UNREAD = "notice.checks_unread"
"""The runner has a text for the reason `checks_unread` of a notice of auto-merge (ADR-695 section 10 point 7): the hub
names it (`agent_hub.automerge.store.UNREAD`) only to such a device. An older runner drops a waiting reason it has no
text for, so it is told `checks` or `guard` as before."""
IDLE_LIVE = "idle.live"
"""The runner takes a new `idle.session_s` and `idle.vm_s` of `decisions` without a restart of its daemon
(contracts/changes/IDLE-LIVE.md): the hub shortens the two while sessions wait for room (`agent_hub.device.decisions`,
ADR-4588) only for such a device. An older runner restarts itself for every changed value, which ends the sessions that
start there, so it keeps the stored idle times."""
VM_CPUS = "vm.cpus"
"""The runner reads `child_vm_cpus` of the registration answer of `subagent.request` (ADR-1085): the hub answers the
field only to such a device, whose parser takes it."""
REVIEW_ONCE = "review.once"
"""The runner names `review_once` in every registration of a type that can write a review comment (ADR-1145): the hub
refuses such a registration without it only from a device that announced it (`agent_hub.operations.reviews`)."""
READY_HUB = "ready.hub"
"""The runner decides no Ready and writes none (WP-29b of ADR-1932, ADR-1939): it names `ready_target` in every
registration of `github.update_pull_request` that passed its checks, and the hub decides Ready from its own facts and
writes it (`agent_hub.operations.readying`, check H3e). Only for such a device; an older runner, which still decides
Ready with its own rule, is never refused for the missing field - only by its runner version, below
`agent_hub.automerge.rules.policy.GATE_WORK_MINIMUM` (`features_and_version`, ADR-1932)."""
REVIEW_ENDED = "review.ended"
"""The runner reads `review_ended` of a registration answer (contracts/changes/PULL-RECORDS-REVIEW-ENDED.md): the hub
names its end of a review comment while the switch `records_decide` is on (`agent_hub.operations.reviews.ended`) only
to such a device, whose parser takes the field; an older runner's parser refuses it, so it reads the neutral reason of
`params_invalid` as before."""
PROGRAM_LOGIN = "login.program"
"""The runner runs the second agent program's subscription login (`program.login`, the owner decision of 2026-12-14):
its login area handles the kind and the program's device-code login command resolves exactly as the login starts it:
the absolute path of the pinned build the installation puts on the host, fixed in the runner's code (no device
setting), announced only together with `subscriptions` (the login takes the first program's paths only) - the second
program's twin of `subscriptions` without `login.cli_missing`. The hub offers the purpose `program_login` only to
such a device (`agent_hub.requests.purposes`) and stores a `program.login` only for it (`409 peer_outdated` otherwise,
`agent_hub.requests.store`): every login on another device would end at once."""
PROGRAM_OPTIONS = "login.program_options"
"""The runner's `program.login` takes every option of the first program's login (`mode`, `email`, `account`,
`extended`, `vnc`, `mailbox`, the follow-ups `click` and `relay`; the owner's order of 2026-12-27, ADR-1027). Every
runner of the release announces it; whether the device runs that login at all says `PROGRAM_LOGIN`: this one without
that one means that the login program is missing there (`login_cli_missing` of the clients). The hub offers the
purposes `program_parallel` and `program_screen` only to a device that announced both (`agent_hub.requests.purposes`):
an older runner refuses such a body (`upstream_error`), so clients send it the plain login only."""
SUBSCRIPTION_ADDRESSES = "subscriptions.addresses"
"""The runner stores a subscription login together with the sealed address of its account (ADR-1892 section 6e). The hub
refuses such a write without it, so it offers a login only to a device that announced this
(`agent_hub.requests.purposes.can`)."""
RELEASE_REVIEW = "github.release_review"
"""The runner carries out `github.release_review` (ADR-1821 section 7): it checks a release approval itself and submits
the GitHub review of exactly the released commit through the platform's GitHub App in the approving person's name, as a
central executor only. Every runner of the release announces it; the hub offers the purpose `release_review` only to a
central executor that announced it and stores the request only for it (`403 device_not_assigned` for any other device,
`409 peer_outdated` for an executor without it)."""
PERSON_ACT = "github.person_act"
"""The runner carries out `github.person_act` (ADR-3726): one act of a person on GitHub - a merge, Ready, an approval, a
close, a reopening, a re-run or a start of a workflow - through that person's own connected account, as a central
executor only. Every runner of the release announces it; the hub offers the purpose `person_act` only to a central
executor that announced it and stores the request only for it (`403 device_not_assigned` for any other device, `409
peer_outdated` for an executor without it)."""
PERSON_ACT_AGENT = "github.person_act_agent"
"""The runner takes a `github.person_act` that the person's agent with full access signed itself (ADR-4749, group C): it
checks the agent's kind in its own verified log of the organization it decides for. The hub stores such a request only
for an executor that announced it (`409 peer_outdated`); an older one ends it `act_invalid`."""
CAPACITY_MOVE = "capacity.move"
"""The runner takes part in the moves of ADR-631 and ADR-1284 (protocol compatibility, no switch): it takes
`child_elsewhere` in the registration answer of `subagent.request` (an older runner's parser refuses that answer,
contracts/changes/ADR-631.md), answers the release requests of `capacity_move`, and claims a start outside the
permitted access while the hub sends `outside_claims` (ADR-775 section 3; an older runner does not claim). The hub
sends `capacity_move` and `outside_claims` only to such a device (`agent_hub.capacity.device_state`,
`agent_hub.loki.device_state`), places a child elsewhere only when the parent's device and the child's both announced
it (`agent_hub.operations.placement.device_for`) and moves a task by ADR-631 or an early move of ADR-1284 only from
and to such devices (`agent_hub.capacity.room.for_moves`); a device without it keeps the behaviour it had before: its
children stay with it and no ADR-631 move asks it to release a session. The queue moves of ADR-953 after 600 s are
unchanged (`queue_move`, which such a runner answers)."""
SUBAGENT_RETRY = "subagent.retry"
"""The runner follows the hub's next attempt of a subagent a device refused for lack of capacity (the owner's order of
2026-12-15, `agent_hub.sessions.child_retry`): it records the attempt `remote_children[]` lists with `retry_of`, acts
on it with the first child's session ID and names the reason in `get_subagent_result`, and as the attempt's device it
takes an instruction that names the first child (`sessions[].retry_of`). The hub creates an attempt only for a parent
whose device announced it, places it only on a device that announced it and lists the fields only to such a device:
the parser of an older runner refuses unknown fields of the device state."""
ADMIN_PRIVATE = "model.admin_private"
"""The runner admits an access order of a session of an admin's private organization on a subscription released for an
organization its owner is an active admin of, by its own verified logs, while the device state names
`subscriptions.admin_private` (ADR-1907, `agent_runner.model.hosted.admin_orgs`). The hub counts such an organization
for a session only on a device that announced it - for a device of the central relay only while every central executor
of the relay announced it as well (`agent_hub.subscriptions.shared.RELAY_ADMITS`) -, and for the views of the private
organization only while one of its devices did (`agent_hub.subscriptions.shared.ON_DEVICE`, `ON_ORG_DEVICE`): an
older runner or executor would refuse the order, and its refusal would bar the record for every session
(`runner_refused`, `agent_hub.models.limits`)."""
PROGRAM_RECORDS = "model.program_records"
"""The runner keeps the subscriptions of the second agent program an organization holds by their record ID, renews and
opens each of them (ADR-1882, "Amendment of 2026-12-24: several subscriptions of the second program per organization").
An older runner keeps one per organization, the primary one, so the hub judges and orders a further record only for a
session on a device that announced this (`agent_hub.models.access._program_reads`). While no device of the
organization did (`agent_hub.subscriptions.shared.taking_further`), it counts none for a reviewer, for the question
whether a task can start the preferred Review 2 model or for the model picker, and the lists of subscriptions show it as
not usable. A reviewer that needs one, and its next attempt after a refusal, goes only to such a device
(`agent_hub.operations.placement.device_for`, `agent_hub.sessions.child_retry`). It stores a `program.login` that names
a subscription only for such a device (`agent_hub.requests.store._program_slot`, `409 peer_outdated` otherwise). The
runner renews and reports a further record only towards a hub of `subscriptions.api` 9
(`agent_hub.subscriptions.device_state.API`), which is raised in the same release."""
PROGRAM_PERSONAL = "model.program_personal"
"""The runner treats a person's subscriptions of the second agent program like those of the first one (ADR-1882,
"Amendment of 2026-12-27: both programs alike"): it keeps every record of the person by its ID, logs one in by its ID,
opens a released one for a session only when the sealed use allows it, and reads `kind` of a row of
`subscriptions.shared`. An older runner keeps the primary one alone and takes every shared row for a record of the first
program, so the hub lists releases of the second one only to a device that announced this
(`agent_hub.subscriptions.store.shared_for`) and stores a `program.login` that names a further subscription of a person
only for such a device (`agent_hub.requests.store._program_slot`, `409 peer_outdated` otherwise)."""
PROGRAM_RENEWAL = "central.program_renewal"
"""The central executor files a handed renewal by the kind its sealed record names (ADR-538 step P2,
`agent_runner.central.renewals`). An older executor files every one as one of the first kind, so the hub hands a pending
renewal of the second kind only to an executor that announced this (`agent_hub.central.renewals.hand_over`); without one
the runner device keeps and writes it itself, as before. Every runner of the release announces it."""
RENEWAL_FRESHNESS = "central.renewal_freshness"
"""The central executor never writes the access token of a handed renewal over a newer one of the same refresh token
(`agent_runner.quota.renewal.outdated`, for both kinds of subscriptions). An older executor does not compare, so the hub
lists and hands a renewal it opened again (`hub.renewal_handover.reopened`) only to an executor that announced this;
every other renewal goes to every executor (`agent_hub.central.renewals`). Every runner of the release announces it."""
OWN_RECORDS = "subscriptions.own"
"""The runner opens a further subscription of the session's owner whose sealed use names the owner itself for every
session of that person (ADR-1882, "Built: the own sessions as a use"), as it opens one that names the session's
organization. An older runner knows no such use and refuses the order as released for no organization, so the hub lists
such a record (`agent_hub.subscriptions.store.shared_for`) and orders it (`agent_hub.subscriptions.shared.TAKES_OWN`)
only for a device that announced this; the owner's other records serve there as before."""
OWN_WORDS = "subscriptions.own_words"
"""The runner takes a person's primary record of the first agent program for the login of the own sessions with a name,
a note or a mailbox too (ADR-1882 as amended on 2026-12-29). An older one takes a record with a name, a note or a use
for a further one, so such a record that comes back from an organization becomes no primary one while a device of the
person lacks this (`agent_hub.subscriptions.orgowned.put_item`)."""
WORK_PLACED = "work.placed"
"""The runner holds a work VM the hub placed on another device and serves one placed on itself (ML-18 of
docs/platform/runner-host-inventory.md, second part; `agent_runner.workvm.remote`): as the source it takes the answer
`placed` of `POST /v1/device/work-start` and sends the session's calls over the placement's stream, as the target it
carries out `work_placements` of its desired state. While the switch `work_vm_anywhere` is on the hub places a work
start of such a caller on any eligible device that announced it as well (`agent_hub.workplace.store`), and every other
runner keeps today's answers: the parser of an older runner refuses the state `placed`. Both runners must also be at
least `agent_hub.device.runner_version.KEPT_DISK_VERSION`."""
CENTRAL_HOST = "host.central_executor"
"""The device is the central executor's Linux host (`agent_runner.sync.ws.CENTRAL_HOST`, ADR-538 sections 1 and 2): a
VM on the hub host, never a runner device, so the platform's device list (`agent_hub.platform.fleet`) and the free
capacity chart of an organization (`agent_hub.monitoring.capacity`) leave it out by the rule `central_host_sql`."""


def central_host_sql(device: str, feature: str = "%s") -> str:
    """The rule that the device row `device` (an alias of `hub.device`) is a central executor's host, the one definition
    of the fleet (`agent_hub.platform.fleet.CENTRAL_HOSTS_SQL`) and the capacity chart
    (`agent_hub.monitoring.capacity.MEMBERS`): its runner announced `CENTRAL_HOST` - bound to the placeholder `feature`
    - or a stored central certificate names it (`hub.central_certificate`, any row, valid or not: a host named there
    never provides VMs, central-executor.md section 2; a probe of the certificate's primary key, whose first column is
    the device). The rule names no state: each reader decides which devices it reads at all. `device.features` is never
    NULL (`NOT NULL DEFAULT '{}'`, migration `0013_admit`) and only a connection replaces it (`record_features`), never
    a removal, so `NOT` of the rule keeps every runner device and a removed or retired host stays a host."""
    return (
        f"({feature} = ANY({device}.features)"
        f" OR EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = {device}.id))"
    )


RUN_PLACED = "run.placed"
"""The runner takes part in placed runs (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776): as a source it asks the hub for
the VM of a `test.run` with a work start of kind `run` and follows the answer `placed` (the export is sealed to the
target and sent as `run.*` frames on the device socket, which the hub hands on and keeps nothing of,
`agent_hub.runplace.stream`), and as a target it carries out the `run_placements` of its desired state. The hub places
a run only on a device that announced it - a certified platform device or an own device of the task's organization,
the session's own device by the same path (`agent_hub.runplace.store.PARTICIPANT_SQL`) - and never grants such a
runner a run's VM locally; a runner without it obtains its test runs' VMs as before."""
RUN_RELAY = "run.relay"
"""The runner carries the stream of a placed run or work VM over the relay process of the hub (`agent_hub.relay`): it
follows the frame `run.relay` that answers its `run.open`. The hub sends that frame only when both devices announced it
on their present connection (`agent_hub.relay.paths`); otherwise the frames pass over the device sockets as before."""
SELF_PULL = "wait.self_pull"
"""The runner asks for its own pull wherever it waits for one (`agent_runner.subagents.remote`, `_settled` and `_late`),
so it needs no `events` hint of a kind it does not consume or fetches by name (ADR-1191): the hub leaves those hints out
only for a connection that announced it, read from the socket in memory (`agent_hub.stream.service`, `UNCONSUMED` of
`agent_hub.stream.publish`); every other runner still gets them. The name sorts after every other token but
`work.placed`, so a hub of an older, smaller `MAX_FEATURES` cuts these two before any other."""
PROGRAM_SESSIONS = "program.sessions"
"""The runner runs the session types of the second agent program that need more of it than the program's runtime
(`agent_hub.agents.session_types`): a window of the agent tool only in a VM whose guest holds the entry's
`guest_change`, and the hosted orchestrator on a record of an organization of its owner. The hub places such a session
only on a device that announced it (`agent_hub.scheduler.load.with_type`)."""
LOKI_PENDING = "loki.pending"
"""The runner takes `{outcome: "pending"}` as the answer of `POST /v1/device/loki/query` and asks again with the same
body (ADR-1191 section 4, contracts/changes/LOKI-PENDING.md): the hub then runs the query after the request
(`agent_hub.loki.pending`). An older runner ends the operation at that answer, so its request waits for the log
store."""
START_CONFIRMED = "start.confirmed"
"""The runner opens a session in its new VM only after the hub took its `vm_ready` (ADR-2928,
`agent_runner.sync.confirm`): when the hub ended the session meanwhile, the start ends there and never runs an
agent. So the hub may place a session that got no VM in a short time on another device
(`agent_hub.failover.watchdog.PLACE_SECONDS`) and is certain that the first device does not start it later. For a
device without it the hub waits the long limit (`agent_hub.failover.watchdog.MAX_SECONDS`), as before."""
SUBAGENT_BESIDE = "subagent.beside"
"""The runner starts a subagent the hub placed on its parent's own device after the registration (ADR-2928, gap V5 (a)
of ADR-1774): the entry of `sessions` carries `child_prompts` without `parent_elsewhere`, and the runner takes the
child over as one its session requested (`agent_runner.subagents.remote.BESIDE`). With it the parent's device is
a candidate of a waiting child like every other one (`agent_hub.sessions.child_retry.taking`); a device without it
refuses such a child (`subagent_not_requested`), so the hub places none there."""
CHILD_PROGRAM = "child.program"
"""The runner reads `child_program` of the registration answer of `subagent.request` (ADR-1027,
contracts/changes/ADR-1027-child-program.md) and starts the child on that agent program. The hub answers the field only
to such a device, whose parser takes it, and leaves a child of another program than the first one on its parent's device
only when that device announced it (`agent_hub.operations.placement.parent_starts`): an older runner would start the
first program on the other one's access."""
MAX_FEATURES = 88
"""Room for every token a runner announces (its history: 44 with `central.revocation`, ADR-538 step P4,
`code.runner_outdated` (`agent_hub.compat.KNOWS_CODE`), `subagent.retry`, the owner's order of 2026-12-15,
`review.once`, ADR-1145, `capacity.move`, ADR-1284, `login.program`, `vm.cpus`, ADR-1085, `mac.booking`, ADR-1106,
`profile.tools`, ADR-1012, `agent.codex-app-server` and `agent.antigravity-cli`, ADR-1027, and ADR-538 steps P2 to P4:
the 32 of `agent_runner.sync.ws.FEATURES` with `telegram`, ADR-706, `code.runner_outdated`, `orchestrator.lookups`,
ADR-912, `profile.tools`, `mac.booking`, `vm.cpus`, `capacity.move`, `review.once` and `subagent.retry`, the three
GitHub ways and `ci.checks` after a CI area, ADR-631, the two `agent_runner.sync.ws.RELAY_FEATURES` of an installation
with the relay's settings, the three `agent_runner.sync.ws.CENTRAL_FEATURES` every runner of these steps announces, the
two runtime features of an attested golden and `login.program` of a device that runs the second program's login) and
some more; a token cut off here would read as a missing feature (`409 peer_outdated`), so a hub test keeps the runner's
full announcement whole.

52 since `run.placed` (ADR-1776): the largest valid announcement - a central executor with every GitHub way, a CI area,
the relay's settings, both attested programs and the second program's login - was then 48 tokens (the 33 of
`agent_runner.sync.ws.FEATURES`, the three GitHub ways, `ci.checks`, `ci.central_build`, `login.program`, the two
`RELAY_FEATURES`, the three `CENTRAL_FEATURES`, the two runtime features, `central.builds` and `central.builds.socket`),
which left no room under 48; 52 leaves room for four. Since `ready.hub` (ADR-1939, WP-29b) `FEATURES` holds 34, so that
announcement is 49 tokens and 52 still leaves room for three. A protocol size, no latency or resource budget: the hub
stores at most this many tokens of at most 32 characters each (`hub.device.features`, at most 1,715 bytes of header
value; the 48 of today are 719), and `devices[].features` of `GET /v1/me/devices` takes as many (`maxItems` of
`contracts/api/me-devices.response.json`). Rollout: a hub of 48 keeps every announcement of 48 tokens or fewer whole and
cuts only `vnc`, the last sorted token, of a fully configured central executor's 49.

56 since `ci.placed_check` (ML-20, the checks the hub places on the device) beside `run.placed` and `ready.hub`: the
largest valid announcement is 50 tokens, 56 leaves room for six; at most 1,847 bytes of header value (the 50 of today
are 745), and `devices[].features` of `GET /v1/me/devices` takes as many (`maxItems` 56). A hub of 52 keeps all 50
tokens of a runner of this release whole as well; a hub of 48 cuts the last two sorted tokens, `vm.cpus` and `vnc`.

Since `model.admin_private` (ADR-1907) `agent_runner.sync.ws.FEATURES` holds 35, so the largest valid announcement is
51 tokens (765 bytes of header value) and 56 still leaves room for five; a hub of 52 keeps all 51 whole as well, and a
hub of 48 cuts the last three sorted tokens, `vm.choice`, `vm.cpus` and `vnc`.

Since `review.ended` (contracts/changes/PULL-RECORDS-REVIEW-ENDED.md) `agent_runner.sync.ws.FEATURES` holds 36, so the
largest valid announcement is 52 tokens and 56 still leaves room for four; a hub of 52 keeps all 52 whole as well, and
a hub of 48 cuts the last four sorted tokens (`test_a_hub_of_the_previous_bound_keeps_the_largest_announcement_whole`
names them).

Since `wait.self_pull` (ADR-1191) `agent_runner.sync.ws.FEATURES` holds 37, so the largest valid announcement is 53
tokens and 56 still leaves room for three; the token sorts last, so a hub of 52 cuts only it and a hub of 48 cuts it and
the same four as before - neither reads it.

Since `github.release_review` (ADR-1821 section 7) `agent_runner.sync.ws.FEATURES` holds 38, so the largest valid
announcement is 54 tokens and 56 still leaves room for two. The new token sorts early and stays; a hub of 52 cuts `vnc`
beside `wait.self_pull` and a hub of 48 `terminal` beside the five of before, both only of a fully configured central
executor: until that hub is updated it offers no screen of a login there.

Since `model.program_records` (ADR-1882) `agent_runner.sync.ws.FEATURES` holds 39, so the largest valid announcement is
55 tokens and 56 still leaves room for one. This token stays as well; a hub of 52 cuts `vm.cpus` too and a hub of 48
`telegram` too, again only of a fully configured central executor: until that hub is updated it names no size of a
child's VM there, and one of 48 refuses a Telegram request to it (`409 peer_outdated`).

60 since `mac.refusal` (ADR-1106, contracts/changes/MAC-BOOKING-REFUSED.md): `agent_runner.sync.ws.FEATURES` holds 40,
so the largest valid announcement is 56 tokens (849 bytes of header value), the whole bound with no room left, as 48
tokens once were under 48; 60 leaves room for four, at most 1,979 bytes of header value, and `devices[].features` of
`GET /v1/me/devices` takes as many (`maxItems` 60). A hub of 56 keeps all 56 whole; a hub of 52 cuts the last four
sorted tokens of a fully configured central executor and a hub of 48 the last eight, `task.model` beside the seven of
before (`tests/platform/hub/device/test_features.py` names them). The booking a Mac's runtime item names needs no token:
the item says itself that the runner metered it towards `billing.api >= 4` (`names_booking`,
contracts/changes/MAC-BOOKING-RUNTIME.md).

Since `loki.pending` (ADR-1191, contracts/changes/LOKI-PENDING.md) `agent_runner.sync.ws.FEATURES` holds 41, so the
largest valid announcement is 57 tokens and 60 still leaves room for three. The token sorts early and stays; a hub of 56
cuts only `wait.self_pull`, which it reads: until that hub is updated it sends a fully configured central executor every
hint. A hub of 52 and one of 48 cut one more token each (`tests/platform/hub/device/test_features.py` names them).

Since `ci.measuring` (ADR-2852) a device with a CI area announces one more, so the largest valid announcement is 58
tokens and 60 still leaves room for two. A hub of 56, 52 or 48 cuts one more token each, `vnc`, `terminal` and
`subscriptions`, only of a fully configured central executor, which hosts no such VM.

Since `start.confirmed` and `subagent.beside` (ADR-2928) `agent_runner.sync.ws.FEATURES` holds 43, so the largest valid
announcement is 60 tokens, the whole bound of 60 with no room left. Both sort early and
stay in a hub of 56, which cuts the last four sorted tokens of a fully configured central executor (`vm.choice`,
`vm.cpus`, `vnc` and `wait.self_pull`); a hub of 52 cuts eight and one of 48 twelve, of which `subagent.beside` is the
first (`tests/platform/hub/device/test_features.py` names them).

64 since `log.capacity` (contracts/changes/VM-SLOTS.md): `agent_runner.sync.ws.FEATURES` holds 44, so the largest
valid announcement is 61 tokens; 64 leaves room for three, at most 2,111 bytes of header value, and
`devices[].features` of `GET /v1/me/devices` takes as many (`maxItems` 64). The token sorts early and stays; a hub of 60
cuts only `wait.self_pull`, which it reads: until that hub is updated it sends a fully configured central executor every
hint. A hub of 56, 52 or 48 cuts one more token each, `terminal.files`, `subscriptions.parallel` and `start.confirmed`,
only of a fully configured central executor.

Since `work.placed` (ML-18, contracts/changes/ML-18-ANNOUNCED.md) `agent_runner.sync.ws.FEATURES` holds 45, so the
largest valid announcement is 62 tokens and 64 still leaves room for two. The token sorts last, so a hub of 60, 56, 52
or 48 cuts it beside the tokens it cut before, only of a fully configured central executor: until that hub is updated it
places no work VM from or to that device.

Since `subscriptions.addresses` (ADR-1892 section 6e, contracts/changes/SUBSCRIPTION-ADDRESS-REQUIRED.md)
`agent_runner.sync.ws.FEATURES` holds 46, so the largest valid announcement is 63 tokens and 64 leaves room for one.
The token stays in a hub of 60 or 56, and no hub of 52 or 48 reads it. A hub of 60 cuts `vnc` beside `wait.self_pull`
and `work.placed`: until that hub is updated it offers no screen of a login on a fully configured central executor. A
hub of 56 cuts `terminal` as well, one of 52 or 48 this token, only of such an executor.

Since `program.sessions` (ADR-544, contracts/changes/SECOND-PROGRAM-TERMINAL.md) `agent_runner.sync.ws.FEATURES` holds
47, so the largest valid announcement is 64 tokens and 64 leaves room for none. The token sorts in the middle and stays;
a hub of 60, 56, 52 or 48 cuts one more token for it, `vnc`, `terminal`, `subscriptions` and `run.placed`.

Since `child.program` (ADR-1027, contracts/changes/ADR-1027-child-program.md) `agent_runner.sync.ws.FEATURES` holds 48,
so the largest valid announcement is 65 tokens. The token sorts early and stays; a hub of 64 cuts `work.placed` alone,
and one of 60, 56, 52 or 48 cuts one more token for it, `vm.choice`, `task.model`, `subagent.retry` and `review.once`.

72 (contracts/changes/AGENT-FEATURES-BOUND.md): several features come at the same time, each with its own change, and 64
has no room for all of them on a fully configured central executor. The bound leaves room beyond those, as every raise
before did; a feature that fits needs no change here. At most 2,375 bytes of header value, and `devices[].features` of
`GET /v1/me/devices` takes as many (`maxItems` 72). A hub that is still on a smaller bound keeps the first sorted tokens
and cuts the last ones, `work.placed` first (`tests/platform/hub/device/test_features.py` names them in their order).

Since `model.program_personal` (ADR-1882 as amended on 2026-12-27) `agent_runner.sync.ws.FEATURES` holds 49, so the
largest valid announcement is 66 tokens and 72 leaves room for six. The token sorts early and stays; a hub of 64 cuts
`wait.self_pull` beside `work.placed`, and one of 60, 56, 52 or 48 cuts one more token for it, `terminal.files`,
`subscriptions.parallel`, `subagent.beside` and `review.ended`, only of a fully configured central executor.

Since `login.program_options` (ADR-1027 as amended on 2026-12-27) `agent_runner.sync.ws.FEATURES` holds 50, so the
largest valid announcement is 67 tokens and 72 leaves room for five. The token sorts early and stays; a hub of 64, 60,
56, 52 or 48 cuts one more token for it, `vnc`, `terminal`, `subscriptions.addresses`, `start.confirmed`
and `ready.hub`, only of a fully configured central executor.

Since `github.person_act` (ADR-3726) `agent_runner.sync.ws.FEATURES` holds 51, so the largest valid announcement is 68
tokens and 72 leaves room for four. The token sorts early and stays; a hub of 64, 60, 56, 52 or 48 cuts one more token
for it, `vm.cpus`, `telegram`, `subscriptions`, `run.placed` and `prompt.withdraw`, only of a fully configured central
executor.

Since `subscriptions.own_words` (ADR-1882 as amended on 2026-12-29) `agent_runner.sync.ws.FEATURES` holds 52, so the
largest valid announcement is 69 tokens and 72 leaves room for three. The token sorts late: a hub of 64, 60 or 56 cuts
it as well of a fully configured central executor, and the clients then treat that device as an older runner.

Since `central.program_renewal` (ADR-538 step P2) every runner announces one more, so the largest valid announcement is
70 tokens and 72 leaves room for two. The token sorts early and stays; a hub of 64, 60, 56, 52 or 48 cuts one more token
for it, only of a fully configured central executor.

Since `central.renewal_freshness` (ADR-538 step P2) every runner announces one more, so the largest valid announcement
was 71 tokens and 72 left room for one. The token sorts early and stays; a hub of 64, 60, 56, 52 or 48 cuts one more
token for it, only of a fully configured central executor.

Since `subscriptions.own` (ADR-1882, "Built: the own sessions as a use") every runner announces one more, so the largest
valid announcement is 72 tokens. A hub of 72 keeps them all and has no room for another one, so the bound rises to 80
(contracts/changes/AGENT-FEATURES-BOUND.md): at most 2,639 bytes of header value, and `devices[].features` takes 80. The
token sorts before `subscriptions.own_words`: a hub of 64, 60, 56, 52 or 48 cuts it or one more token for it, only of a
fully configured central executor.

Since `child.refusal` (ADR-4487) every runner announces one more, so the largest valid announcement is 73 tokens and 80
leaves room for seven. The token sorts early and stays; a hub of 72 or less cuts one more token for it, only of a fully
configured central executor.

Since `idle.live` (contracts/changes/IDLE-LIVE.md) every runner announces one more, so the largest valid announcement is
74 tokens and 80 leaves room for six. The token sorts early and stays; a hub of 72 or less cuts one more token for it,
only of a fully configured central executor.

Since `rerun.heavy` (contracts/changes/RERUN-HEAVY.md) every runner announces one more, so the largest valid
announcement is 75 tokens and 80 leaves room for five. A hub of 72 or less cuts one more token for it, only of a fully
configured central executor.

Since `hold.files` (ADR-4767) every runner announces one more, so the largest valid announcement is 76 tokens and 80
leaves room for four. The token sorts early and stays; a hub of 72 or less cuts one more token for it, only of a fully
configured central executor.

Since `notice.checks_unread` (ADR-695 as amended on 2027-01-01) every runner announces one more, so the largest valid
announcement is 77 tokens and 80 leaves room for three. A hub of 72 or less cuts one more token for it, only of a fully
configured central executor.

Since `browser.operate` (ADR-5285) every runner announces one more: counted as `test_features.py` does, the largest
valid announcement is 79 tokens, so the next feature has to raise the bound. The token sorts early and stays; a hub of
72 or less cuts one more token for it, only of a fully configured central executor.

Since `log.agent_access` (ADR-4880) every runner announces one more, so the largest valid announcement is 80 tokens. A
hub of 80 keeps them all and has no room for another one, so the bound rises to 88
(contracts/changes/AGENT-FEATURES-BOUND.md): at most 2,903 bytes of header value, and `devices[].features` takes 88. The
token sorts early and stays; a hub of 72 or less cuts one more token for it, only of a fully configured central
executor.

Since `log.agent_chain` (ADR-5003) every runner announces one more, so the largest valid announcement is 81 tokens and
88 leaves room for seven. The token sorts early and stays; a hub of 80 cuts `work.placed`, the last sorted token, only
of a fully configured central executor, and one of 72 or less cuts one more token for it.

Since `github.person_act_agent` (ADR-4749) every runner announces one more, so the largest valid announcement is 82
tokens and 88 leaves room for six. The token sorts early and stays; a hub of 80 cuts `wait.self_pull` beside
`work.placed`, only of a fully configured central executor."""
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")


def parse_features(value: str | None) -> tuple[str, ...]:
    """The well-formed, distinct feature tokens of the header value, sorted (at most `MAX_FEATURES`)."""
    tokens = {token.strip() for token in (value or "").split(",")}
    return tuple(sorted(token for token in tokens if _TOKEN_RE.fullmatch(token)))[:MAX_FEATURES]


def record_features(connection: Connection, device_id: object, features: Iterable[str]) -> None:
    """Replace the announced features of a device."""
    connection.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s AND features IS DISTINCT FROM %s",
        (list(features), device_id, list(features)),
    )


def outdated_devices(connection: Connection, devices: Iterable[str], feature: str = LOG_ADMIT) -> list[str]:
    """The devices of `devices` that have not announced `feature`, sorted."""
    wanted = sorted(set(devices))
    if not wanted:
        return []
    rows = connection.execute(
        "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND NOT (%s = ANY(features))", (wanted, feature)
    ).fetchall()
    return sorted(str(row[0]) for row in rows)


def announced(connection: Connection, device_id: object, feature: str) -> bool:
    """The device announced `feature` on its last connection (the row `agent_hub.device.row` keeps, when kept)."""
    kept = device_row.kept_for(device_id)
    if kept is not None:
        return feature in kept.features
    row = connection.execute("SELECT %s = ANY(features) FROM hub.device WHERE id = %s", (feature, device_id)).fetchone()
    return row is not None and bool(row[0])


RENEWAL_HEADER = "agent-renewal-features"
"""The header of a request in which the asking runner names those of `RENEWAL_ABILITIES` it has."""
RENEWAL_ABILITIES = frozenset({PROGRAM_RENEWAL, RENEWAL_FRESHNESS})


def renewal_abilities(value: str | None) -> frozenset[str] | None:
    """What the header `RENEWAL_HEADER` of a request names; None without the header, from a runner of before it."""
    return None if value is None else RENEWAL_ABILITIES.intersection(parse_features(value))


def asking(connection: Connection, device_id: object, named: frozenset[str] | None) -> frozenset[str]:
    """Those of `RENEWAL_ABILITIES` the runner has that sent the present request, which named `named`
    (`renewal_abilities`). `device.features` holds what the last live channel announced, and after a rollback the older
    runner asks before its channel is back: so `RENEWAL_FRESHNESS` counts only when the request names it. A runner that
    announces it names its abilities in every request, so a request without them is another, older runner's and has
    none. Only while the last announcement is one of before both does it still tell `PROGRAM_RENEWAL`."""
    if named is not None:
        return named
    announced_before = features_of(connection, device_id)
    return frozenset() if RENEWAL_FRESHNESS in announced_before else announced_before & {PROGRAM_RENEWAL}


OTHER_ANNOUNCED = (
    "SELECT EXISTS (SELECT 1 FROM hub.wg_device a JOIN hub.device d ON d.id = a.device_id"
    " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL AND a.device_id <> %s AND d.state = 'active'"
    " AND %s = ANY(d.features))"
)
"""The statement of `other_announced`, with the workgroup, the device to leave out and the feature as parameters."""


def other_announced(connection: Connection, wg_id: object, device_id: object, feature: str) -> bool:
    """Whether another active device assigned to the workgroup than `device_id` announced `feature` - online or not,
    with room or not: whether an attempt after a refusal could ever start somewhere (`subagent.retry`,
    `agent_hub.sessions.child_retry.other_device`). A first child that waits asks more of such a device
    (`agent_hub.operations.placement.other_mover`, `agent_hub.scheduler.load.other_structural`)."""
    row = connection.execute(OTHER_ANNOUNCED, (wg_id, device_id, feature)).fetchone()
    return bool(row is not None and row[0])


def features_of(connection: Connection, device_id: object) -> frozenset[str]:
    """Every feature the device announced on its last connection, in one statement (a probe of the primary key): a
    route that needs several flags of the same device reads them here once instead of one `announced` per flag
    (ADR-1191); the row `agent_hub.device.row` keeps, when kept."""
    kept = device_row.kept_for(device_id)
    if kept is not None:
        return kept.features
    row = connection.execute("SELECT features FROM hub.device WHERE id = %s", (device_id,)).fetchone()
    return frozenset() if row is None or row[0] is None else frozenset(str(token) for token in row[0])


FEATURES_AND_VERSION = "SELECT features, runner_version FROM hub.device WHERE id = %s"
"""The statement of `features_and_version`: a probe of `device_pkey`."""


def features_and_version(connection: Connection, device_id: object) -> tuple[frozenset[str], int | None]:
    """`features_of` together with the runner version the device reported on its last connection
    (`hub.device.runner_version`, `agent_hub.device.runner_version.record`; None: unknown, or no such device), in the
    same one statement (a probe of the primary key): a route that refuses gate work to a runner below
    `agent_hub.automerge.rules.policy.GATE_WORK_MINIMUM` reads the version with the features it reads anyway, so it
    gains no statement (ADR-1191, ADR-1932 amendment of 2026-12-22 point 3). From the row `agent_hub.device.row`
    keeps, when kept."""
    kept = device_row.kept_for(device_id)
    if kept is not None:
        return kept.features, kept.runner_version
    row = connection.execute(FEATURES_AND_VERSION, (device_id,)).fetchone()
    if row is None:
        return frozenset(), None  # no such device: no feature, an unknown version
    # `features` is NOT NULL (migration 0013_admit); `runner_version` is NULL for a runner that named none
    return frozenset(str(token) for token in row[0]), None if row[1] is None else int(row[1])
