"""Device WebSocket client (03-api.md section 6.2, 05-runner.md section 2.3, ADR-013).

`GET /v1/device/ws` with a signed upgrade request (`agent-request-v1` over an empty body). The socket carries hints
and the frames `run.*` of placed runs' streams; the upgrade response and the frames are not response-signed, so nothing
read from it is ever acted upon except through a signed HTTP fetch by the hint handlers, or - for a stream's records -
after the peer device's own signature and seal opened them (`agent_runner.runplace.stream`, `seal`). A `run.*` frame
goes to the daemon's channel at once (`channel_for`), never into the hints' buffer; the channel sends on the socket
while it is open (attached for the session, detached at its end).

- After every (re)connect: the `reconcile` connect hooks, then an outbox push (`Pusher.drain`), then the `pull`
  connect hooks (`sync.extensions`), then hints are dispatched one after the other in arrival order (`sync.hints`) by
  a task of their own, while the socket is read on (2026-12-03: handlers that waited for a busy store held the reading
  for minutes, the hub's buffer for the socket overflowed and every hint in it - also seven `session.control` stops -
  was replaced by one `reconcile`). A hint whose handler only wakes a task of the daemon (`sync.hints.at_once`:
  `session.start`, `reconcile`, `log`, `wraps`, `decertified`, `events`, `session.orchestrator`, `github_events`,
  `notice_now`, `fix_order_now`, `request`, `work.call`) never waits in that line: the reader runs its handler as it
  arrives, also while the connect hooks run (2026-12-26: the starts of sessions waited behind prompts, credentials and
  controls whose handlers ask the hub and the guests, and were dropped with them, `hints_overflow` on every device). At
  most `HINT_BUFFER` of the others wait; beyond, they are replaced by one `reconcile` (`OVERFLOW_HINT`,
  `runner.sync hints_overflow`), as the hub does. When the socket ends, the hints still waiting are dropped: the
  reconcile of the next connect brings what they would have.
- Heartbeat every 15 s: `{"type":"heartbeat","capacity":...,"sessions":[...],"vms":[...]}` from the registered
  providers, with every open session and every VM (ADR-088 section 3): when they do not fit into one frame of
  `MAX_FRAME_BYTES` (or a list would have more than `MAX_LIST_ITEMS`), several complete heartbeat frames follow each
  other, each with the same capacity and its share of `sessions` and `vms` (`split_heartbeat`; the hub uses every
  frame on its own). Only the first of them carries the load measurement (`LOAD_KEYS`), so the hub stores one
  measurement per heartbeat, not one per frame. When the sessions cannot be read, `sessions` is null, "unknown", and
  never an empty list: an empty one says that the device has none, and the hub's watchdog would end sessions at work
  for it (ADR-371). `beat_soon()` sends the next one at once (the VM area calls it on
  every VM state change, so the hub's start estimate, which depends on `pool_ready`, is not up to 15 s old). An early
  frame waits `EARLY_BEAT_S` (the outbox push spacing) first, so a burst of VM changes (pool refill) coalesces into
  one frame.
- The load of the device is measured with the **regular** heartbeat only, every 15 s (ADR-819 section 2): a section
  marked `timed` is told whether the heartbeat is the regular one (`WsClient.heartbeat_frame`), and the capacity of an
  early heartbeat carries no measurement. An early heartbeat never moves the regular one: the regular heartbeat stays
  due `HEARTBEAT_S` after the previous regular one (`WsClient._due`, kept over reconnects), so the device measures
  every 15 s over a window of 15 s whatever the VM area sends in between.
- A normal close by the hub (also when a heartbeat send meets it first) is `ws_closed`, everything else `ws_failed`.
- The upgrade request announces the runner's capabilities in the header `Agent-Features` (`connection_features`;
  `features` supplies the ordinary and GitHub capabilities; ADR-060: the
  hub admits accounts into an org only while every device of it announced `log.admit`; ADR-075: `log.org_assign`
  for assignments to the whole organization, `vm.choice` for the VM of each session named in its transitions;
  KOR-65: the GitHub ways the web may offer for this device; ADR-078: `github.identities`, the hub stores GitHub
  identity choices and defaults only while every active device of the organization announced it; ADR-079:
  `log.policy` for the switches, the operator-subscription list and the role `operator` of the platform log; ADR-096:
  `log.support` for the support release and the role `support`; ADR-471: `log.platform_join` for a platform
  device's own `device_assign_org` and the joins of `platform_join` in the device state; the optional Codex token is
  derived from the exact current ready golden's builder receipt alone). A
  header, not a query parameter: an older hub refuses unknown query parameters but ignores unknown headers.
- The same request names the runner version of this release in the header `Agent-Runner-Version` (`RUNNER_VERSION`,
  KONZEPT E-89): the hub gives no work to a device whose runner is below the version it expects.
- The same request names the commit of the release directory the daemon runs from in the header `Agent-Runner-Commit`
  (`RELEASE_COMMIT`; left out by a runner outside one), so a production rollout can prove what the device runs.
- The same request names the device's hardware (`agent_runner.hardware`, determined once per daemon) in the header
  `Agent-Device-Name` (percent-encoded UTF-8; left out when nothing is known): the proposal for the device's label,
  which an admin's client writes once while the device has none and the web shows while no label is known.
- The same request names the device's own name, the first label of its host name
  (`agent_runner.hardware.this_host_name`, read again for every connection), in the header `Agent-Host-Name`
  (percent-encoded UTF-8; left out for none, an empty one or `localhost`; ADR-3033), whatever the hardware name is.
  It is a display name only, never a choice of the runner: the hub keeps it for a platform device and drops it for an
  organization's own device (E-76, E-78).
- Reconnect backoff 1 s doubling to 30 s with ±20 % jitter, reset after a connection that stayed up 30 s
  (legacy `cmd_sync` rule). Redirects are never followed; no proxy is used.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from importlib import resources
from pathlib import Path
from typing import Any, Protocol, TextIO
from urllib.parse import quote

from websockets.asyncio.client import connect as _ws_connect
from websockets.exceptions import ConnectionClosed, ConnectionClosedOK, WebSocketException

from agent_runner import config as runner_config
from agent_runner import hardware
from agent_runner.runplace.stream import RUN_FRAME, channel_for
from agent_runner.sync import outbox
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.extensions import ConnectHook, HeartbeatSection
from agent_runner.sync.hints import dispatch, runs_at_once
from agent_runner.sync.http import HubRefusal, HubTransportError, Signer, format_time
from agent_runner.sync.push import Pusher, SyncFatal
from agent_runner.vm import golden, records

WS_TARGET = "/v1/device/ws"
FEATURES_HEADER = "Agent-Features"
NAME_HEADER = "Agent-Device-Name"
HOST_HEADER = "Agent-Host-Name"
VERSION_HEADER = "Agent-Runner-Version"
COMMIT_HEADER = "Agent-Runner-Commit"
FROZEN_VERSION = 11
"""The runner version the frozen raises reach (`agent_hub.device.runner_version.RAISES`, whose highest number it equals,
a test): the raises up to it keep their numbers; every later raise is one file of `RAISES_DIR` (ADR-1299, amendment of
2026-12-22). Only the pull request that raises the hub's `MINIMUM` freezes raise files and moves this number on."""
RAISES_DIR = "runner_raises"
"""The directory of the raise files in the package data of `agent_runner`, a byte copy of the hub's (a test)."""


def raise_count(directory: Path | None = None) -> int:
    """The number of raise files in `directory` (default: `RAISES_DIR` of this package), 0 while the directory is
    missing (a release without a raise file ships none). The runner needs only the count, never an order of them: the
    hub keeps the raises (`agent_hub.device.runner_version`)."""
    found = Path(str(resources.files("agent_runner").joinpath(RAISES_DIR))) if directory is None else directory
    if not found.is_dir():
        return 0
    return sum(1 for entry in found.iterdir() if entry.name.endswith(".json"))


RUNNER_VERSION = FROZEN_VERSION + raise_count()
"""The runner version of this release (KONZEPT E-89, ADR-1299, ADR-1932), named in `VERSION_HEADER` on every
connection: the frozen version plus one per raise file, counted once at import (version N is the first N raises in
merge order; a raise is only ever added, so a released number never changes its meaning). A release raises it when its
runner carries out something an older runner does not, by adding one raise file (2 since ADR-1316 P5:
the hub orders attempts with its own head key and the head in the clear, which a runner of version 1 never carries
out; 3 since ADR-1417: the hub lists notices of the kind `coordinator`, which a runner of version 2 drops; 4 since
ADR-1517: the hub lists notices of the kind `pull`, which a runner of version 3 drops; 5 since ADR-1490: the hub lists
notices of the kind `supervision`, which a runner of version 4 drops; 6 since ADR-1836: the device state names
`work_max_cpus`, the cap of an ordinary work VM, which a runner of version 5 ignores; 7 since ADR-1882: the device state
names `review2_models`, the hub's Review 2 model of each base, which a runner of version 6 ignores; 8 since the
ADR-1417 addendum of 2026-12-21: the device state names the turn rules of a mode in `task_modes` and the hub answers
the state of a core pull request, which a runner of version 7 ignores and reads from GitHub; 9 since the ADR-1892
amendment of 2026-12-22: an active admin's click into the check for humans of an organization's login, its consents
and its `vnc.open` of that login count, which a runner of version 8 drops; 10 since ADR-1316 P3: the conflict watch
reports the hub's state of a covered core pull request (`pull`, `unbound`, `core_repos` of `GET /v1/device/pr-watch`),
which a runner of version 9 ignores and reads from GitHub; 11 since ADR-2054: the device state names the scope `run`
among the capped scopes, which a runner of version 10 already caps but whose sentences still offer larger work VMs;
later raises are the files of `RAISES_DIR`, each with its reason; one raise file since ML-20: the device state names
`ci_placements`, the CI checks the hub placed on the device from another device's controller, and `ci_place`, whether
the device may hand a check to the hub, which a runner without that raise file ignores). The hub gives a
device whose running runner is below the version it expects (`agent_hub.device.runner_version.MINIMUM`, never above
this, and raised only for VM operation, `runner_version.RAISES`: 6 since ADR-1836, and again since ADR-1932 withdrew
7) no work. A fact of the release that the runner only reports; it decides nothing with it (rule E-76)."""
_RELEASE_DIRECTORY = re.compile(r"[0-9a-f]{40}")


def release_commit(module: Path) -> str | None:
    """The commit of the release directory `module` (this file) lies in, from its path alone: a release is the worktree
    `<base>/releases/<commit>/` its code is imported from (`scripts/release/runner_update.py`); None for a runner
    installed another way (a checkout, the own-device package)."""
    checkout = module.resolve().parents[3]
    if checkout.parent.name != "releases" or _RELEASE_DIRECTORY.fullmatch(checkout.name) is None:
        return None
    return checkout.name


RELEASE_COMMIT = release_commit(Path(__file__))
"""The commit of the release this daemon runs, read once at import: a later switch of the link `current` changes only
what the next daemon runs. A fact the runner only reports (rule E-76)."""


def commit_headers(commit: str | None) -> dict[str, str]:
    """The header `Agent-Runner-Commit` (none without a commit)."""
    return {} if commit is None else {COMMIT_HEADER: commit}


FEATURES = (
    "run.placed",
    "run.relay",
    "log.admit",
    "log.org_assign",
    "log.platform_join",
    "log.policy",
    "log.support",
    "log.trust",
    "log.agents_alongside",
    "log.agent_access",
    "vm.choice",
    "github.ways",
    "github.identities",
    "github.enablement",
    "github.app",
    "prompt.withdraw",
    "subscriptions",
    "agent.profiles",
    "platform.analysis",
    "subscriptions.parallel",
    "vnc",
    "terminal",
    "terminal.files",
    "browser.operate",
    "task.model",
    "telegram",
    "code.runner_outdated",
    "model.access_order",
    "orchestrator.lookups",
    "model.relay",
    "profile.tools",
    "mac.booking",
    "vm.cpus",
    "capacity.move",
    "review.once",
    "subagent.retry",
    "model.admin_private",
    "model.program_records",
    "model.program_personal",
    "subscriptions.own",
    "ready.hub",
    "review.ended",
    "github.release_review",
    "github.person_act",
    "wait.self_pull",
    "mac.refusal",
    "loki.pending",
    "subscriptions.addresses",
    "program.sessions",
    "start.confirmed",
    "subagent.beside",
    "log.capacity",
    "child.program",
    "work.placed",
    "login.program_options",
    "subscriptions.own_words",
    "child.refusal",
    "idle.live",
    "rerun.heavy",
    "hold.files",
    "notice.checks_unread",
    "ci.central_build",
    "ci.placed_check",
    "ci.measuring",
    "ci.hub_check",
    "vm.named",
)
"""What this runner understands: `log.admit` - membership logs with `admit` entries and platform logs with
`user_certify`/`user_decertify` (the copied verifier of `agent_runner.crypto.log`); `log.agent_access` - the kind of
access of an agent in its certificate and in the entry `agent_access` (ADR-4880); `github.ways` - it announces the
ways of "Connect GitHub" it can run (`features`, KOR-65), so a device without them offers only an existing token;
`prompt.withdraw` - the withdrawal of waiting prompts through `prompt_queue.withdrawn` of the device state (ADR-083
section 3); `subscriptions` - `claude.login` for further subscriptions (`subscription_id`, `name`, `note`, `email`;
ADR-094 section 2), so clients send those fields only to such a device;
`agent.profiles` - the rights profiles of the section `agent_profiles` (ADR-094 section 3); `platform.analysis` - the
session read tools `get_usage`, `list_audit`, `list_workgroup_operations` and `get_metrics` (ADR-097 section 3), so the
hub creates an analysis task only while every device of the organization announced it; `subscriptions.parallel` -
logins of different subscriptions side by side (slot), the record's own mailbox, `account`, `extended`, `click`,
`relay` and `mailbox.check {subscription_id}` (ADR-100 section 7), so clients send those only to such a device;
`subscriptions` and `subscriptions.parallel` are left out while the login program is missing (`LOGIN_FEATURES`,
`login_ready`): then the device takes neither a login nor a mailbox check of a subscription, which serves that login;
`vnc` - `vnc.open` and the root field `vnc` of `claude.login` with its response `needs_human` (ADR-106), so clients
send them only to such a device; `github.enablement` - company GitHub accounts act only in the workgroups they are
enabled for and never in a private organization (ADR-113), so the hub stores an enablement only while every device of
the organization announced it; `github.app` - a company record in the GitHub App form acts through installation tokens
the runner mints (ADR-681), so the hub stores the App form for an organization only while every active device of the
organization announced it; `terminal` - `terminal.attach`, the person's terminal on a session's tmux pane over
SSH (ADR-544), so the agent tool's window asks only such a device and says otherwise that the device is too old;
`terminal.files` - the follow-up `{session, files}` of `terminal.attach` that puts files dragged or pasted into the
window into the session's workspace (ADR-544 section "Files into the window"), so the window filters a dragged path or
a pasted image only for such a device and passes every key on unchanged otherwise; `task.model` - it reads
`model_required` of a desired session and runs the task's model as a required model from the session's first
resolution, which binds it (ADR-791), counting the week of its model's family (ADR-641 sections 2 and 6); `telegram` -
the Telegram bridge of the hosted orchestrator and its device request `telegram.link` (ADR-706), so the hub sends a
link only to such a device and names an older one (`409 peer_outdated`) instead of letting it answer `upstream_error`
(production 2026-12-10: the devices still ran a runner without the bridge after the hub's release);
`code.runner_outdated` - it knows the operation error code `runner_outdated` and the field `runner_outdated: {needs}`
of a registration answer (`agent_hub.compat`), so the hub answers that code only to such a device and to an older one,
whose list of codes does not hold it, the code of the same refusal before (`params_invalid`, for a `github.merge`
`rights_denied`);
`model.access_order` - it carries out the access order of a session (`sessions[].access`, `child_access`;
`model.ordered`) and chooses no model access itself towards a hub that decides it (ADR-818 section 5), so the hub
counts an order for this device as a placement and answers `child_access` to it; `orchestrator.lookups` - it takes
the hosted orchestrator by the profile name the hub sends and maps the browser tools that act in a page to the right
`browser.input` (ADR-912), so the hub sends the orchestrator's read-only lookups only to such a device; `model.relay`
- it reports the guests' boot keys (`relay_key`) and provisions a session on a guest with a boot key with the sealed
grant the hub lists (`sessions[].relay`, ADR-538 section 3a), so the hub lists such sessions to the central executor;
`profile.tools` - it reads `withheld_tools`, `brief` and `children_at_hub` of a profile (rule E-76, ADR-1012 section
2), so the hub adds them to the profiles of the device state and of `child_profile` only for such a device;
`mac.booking` - it carries out the hub's booking order of a dedicated Mac (`mac_booking` of the registration answer of
`mac.request` and `mac.release`, the section `mac_bookings` of the device state, ADR-1106), so the hub answers the
order only to such a device, whose parser takes the field; `vm.cpus` - it reads `child_vm_cpus` of the registration
answer of `subagent.request`, the size of a new VM of a child the device state does not list yet (ADR-1085), so the
hub answers the field only to such a device; `capacity.move` - it takes part in the moves of ADR-631 and ADR-1284: it
takes `child_elsewhere` in the registration answer of `subagent.request` (a remote child, `agent_runner.subagents
.remote`), answers the release requests of `capacity_move` and claims a start outside the permitted access while the
hub sends `outside_claims` (ADR-775 section 3), so the hub places a child elsewhere, moves a task and sends those two
fields only for such a device (protocol compatibility, no switch); `review.once` - it names `review_once` in the
registration of every type that can write a review comment (ADR-1145), so the hub refuses such a registration without
the facts only from such a device and lets the comments of an older runner pass (ADR-1145 as amended 2026-12-15);
`subagent.retry` - it follows the hub's next attempt of a subagent a device refused for lack of capacity
(`subagents.retries`, the owner's order of 2026-12-15), so the hub retries such a child, places the attempt here and
lists `retry_of` only for such a device; `model.admin_private` - it admits an order of a session of an admin's private
organization on a subscription released for an organization its owner is an active admin of, by its own verified logs,
while the device state names `subscriptions.admin_private` (`model.hosted.admin_orgs`, ADR-1907), so the hub places
such a session on such a subscription only on this device and an older runner never refuses (and bars) it;
`model.program_records` - it keeps an organization's subscriptions of the second agent program by record ID, opens
exactly the ordered one, renews each on its own, logs one in by its ID (`program.login` with `subscription_id`, `name`,
`note`) and reports what each needs (`credentials.program_records`, `quota.program_renewal`, ADR-1882 as amended on
2026-12-24), so the hub orders a further record of an organization only to such a device and sends it such a login;
`model.program_personal` - it treats a person's subscriptions of the second agent program like those of the first one:
kept, logged in and renewed by record ID, opened for a session of an organization only when the sealed use allows it,
and it reads `kind` of a row of `subscriptions.shared` (ADR-1882 as amended on 2026-12-27), so the hub lists such
releases and sends the login of a person's further one only to such a device;
`subscriptions.own` - it opens a further subscription of either program whose sealed use names its owner for every
session of that person (`model.operator.own`, ADR-1882 as amended on 2026-12-28), so the hub lists such a record for the
own sessions and orders it only to such a device, and an older runner never refuses it;
`ready.hub` - it decides no Ready and writes none, and names `ready_target` in every registration of
`github.update_pull_request` towards a hub of `limits.api` 9 (WP-29b of ADR-1932, ADR-1939), so the hub decides Ready
for such a device and refuses its registration without the target, while an older runner's passes as before from
version 7 and is refused `runner_outdated` below it (ADR-1932, the hub's `policy.GATE_WORK_MINIMUM`);
`review.ended` - it reads `review_ended` of a registration answer (contracts/changes/PULL-RECORDS-REVIEW-ENDED.md), so
the hub names its end of a review comment while the switch `records_decide` is on only to such a device, whose
session then reads the sentence that names `review.verdict` (`operations.failures.REVIEW_ENDED`);
`github.release_review` - as a central executor it gives the GitHub approval of a release for the person who approved it
(`github.release_review`, ADR-1821 section 7), so the hub releases that request only to a central executor that
announced it;
`github.person_act` - as a central executor it writes an act of a person on GitHub through that person's own account
(`github.person_act`, ADR-3726), so the hub takes that request only for a central executor that announced it;
`wait.self_pull` - it asks for its own pull wherever it waits for one (`subagents.remote`, `_settled` and `_late`,
ADR-1191), so the hub leaves out the `events` hint of a kind no device consumes only for such a device
(`agent_hub.device.features.SELF_PULL`);
`mac.refusal` - it reads `mac_booking_refused` of a registration answer (contracts/changes/MAC-BOOKING-REFUSED.md), so
the hub names which of its two refusals `workvm_unavailable` of a `mac.request` it is only to such a device, whose
session then reads the sentence of that refusal (`operations.failures.MAC_REFUSALS`). The booking of a Mac in its
`runtime` items needs no token: each item metered towards a hub of `billing.api >= 4` says so itself (`names_booking`,
`billing.meter`, contracts/changes/MAC-BOOKING-RUNTIME.md);
`loki.pending` - it takes the answer `pending` of a log query and asks again (`loki.executors`, ADR-1191,
contracts/changes/LOKI-PENDING.md), so the hub runs the query of only such a device after its request;
`subscriptions.addresses` - it stores a subscription login only with its account's address and sends that address
sealed in the request that stores the record (`credentials.addresses`, ADR-1892 section 6e,
contracts/changes/SUBSCRIPTION-ADDRESS-REQUIRED.md), so the hub gives a login to only such a device;
`start.confirmed` - it creates the guest session of a start only after the hub took the session's `vm_ready`
(`sync.confirm`, ADR-2928), so the hub places a session that got no VM in a short time on another device only when the
first one announced it: the start it withdrew never runs there; `subagent.beside` - it starts a child the hub placed on
its parent's own device after the registration (`subagents.remote.BESIDE`, ADR-2928), so the hub gives a waiting child
back to its parent's device only when it announced it;
`log.capacity` - it verifies a `device_certify` whose capacity has the three counters alone
(contracts/changes/VM-SLOTS.md), so the hub appends such an entry only once every active device announced it;
`login.program_options` - its `program.login`, where the device runs that login at all (`PROGRAM_LOGIN`), takes every
option of the first program's (`mode`, `email`, `account`, `extended`, `vnc`, `mailbox`, the follow-ups `click` and
`relay`; the owner's order of 2026-12-27, ADR-1027), its mailbox check reads the mailbox of such a record, and its
`credential.check` takes the kind of that program's subscription, so the hub offers those logins, and the clients that
check, only on a device that announced both (`agent_hub.device.features.PROGRAM_OPTIONS`);
`child.program` - it reads `child_program` of the registration answer of `subagent.request` and starts the child on that
agent program (`sessions.desired.with_program`, contracts/changes/ADR-1027-child-program.md), so the hub leaves a child
of another program than the first one with its parent only on such a device;
`program.sessions` - it runs every session type on the second agent program as on the first one: it starts a session
whose entry names `guest_change` only in a VM whose guest holds that change (`sessions.start`), a window of the second
program needs its terminal (ADR-544), and it opens the record of the second program of an organization of its owner for
the hosted orchestrator (`model.ordered._served_opened`, ADR-320), so the hub places those sessions only on such a
device;
`work.placed` - as a session's device it takes the answer `placed` of a work start and sends the VM's calls over the
device sockets (`workvm.placed_source`), as the VM's device it carries out `work_placements` of its desired state
(`workvm.placed_target`; ML-18, contracts/changes/ML-18-ANNOUNCED.md), so the hub places a work VM only from and to
devices that announced it;
`subscriptions.own_words` - the owner's primary subscription of the first program stays the login of the own sessions
with a name or a note and a sealed use that names the owner, and a login without an ID keeps the name, note, use and
mailbox of the stored one (`model.operator`, `login.requests`, ADR-1882 as amended on 2026-12-29), so the clients give
that record its first name or note only while every device of the owner announced it, and send that login only to such
a device;
`child.refusal` - it reads `child_refused` of a registration answer (`operations.child_refusal`,
contracts/changes/CHILD-REFUSED.md), so the hub names why it refused a `subagent.request` and which models are allowed
only to such a device;
`idle.live` - it takes new idle times of sessions and session VMs without a restart (`decisions.READ_AT_USE`,
contracts/changes/IDLE-LIVE.md), so the hub shortens them while sessions wait for room only for such a device;
`rerun.heavy` - it reads the reason `heavy_workflow` of a refused `github.rerun` (`github.rerun_facts`,
contracts/changes/RERUN-HEAVY.md), so the hub names it only to such a device;
`hold.files` - it has a text for the reasons `rules_mixed`, `rules_release` and `files_unread` of auto-merge
(`github.automerge.REASON_TEXTS`, ADR-4767), so the hub tells them only to such a device;
`notice.checks_unread` - it has a text for the reason `checks_unread` there (ADR-695 section 10 point 7), so the hub
names it only to such a device and tells an older one `checks` or `guard`;
`browser.operate` - a person's agent operates the browser of a session here (`workvm.requests`, ADR-5285), so the agent
tool sends that request only to such a device;
`ci.central_build`, `ci.placed_check`, `ci.measuring` and `ci.hub_check` - the CI VMs the hub
places (`DEVICE_WORK`);
`vm.named` - it runs every session in the VM the hub names (`sessions[].vm` of the device state, `child_vm` of the
registration answer of `subagent.request`; `agent_runner.vm.named`, rule E-110) and chooses none itself, so the hub
sends `child_vm` only to such a device and reads another VM in its report as a defect."""
DEVICE_FLOW = "github.device_flow"
OAUTH_APP = "github.oauth_app"
OPERATOR_GITHUB = "github.operator"
CODEX_APP_SERVER = "agent.codex-app-server"
ANTIGRAVITY_CLI = "agent.antigravity-cli"

CENTRAL_BUILD = "ci.central_build"
"""It builds the central images the hub places on it, in its CI VMs and with the device's end of the archive channel
(ADR-538 section 4c point 3, D-538-6; `agent_runner.ci.central_build.FEATURE`)."""
PLACED_CHECK = "ci.placed_check"
"""It runs the CI checks the hub places on it in its CI VMs (ML-20, `agent_runner.ci.placed.FEATURE`)."""
MEASURING = "ci.measuring"
"""It hosts the VMs of the measuring runs the hub places on it (ADR-2852, `agent_runner.ci.measuring.FEATURE`)."""
HUB_CHECK = "ci.hub_check"
"""It runs the checks of the hub's own CI queue (`ci_checks` of the device state, ADR-1316 P11b,
`agent_runner.ci.hub_checks`), so the hub places one only on such a device."""
DEVICE_WORK = (CENTRAL_BUILD, PLACED_CHECK, MEASURING, HUB_CHECK)
"""The CI VMs a device hosts for the hub. Every runner device of the release announces them: none needs a CI area or a
setting of its own (ADR-1316 P11b, KONZEPT E-78). The hub chooses the device by its room; one without work VMs, or
without the workgroup key a placed check is sealed under, refuses the check and the hub takes the next. Only the central
executor's Linux host leaves them out (`features`): it runs no VM."""
CENTRAL_FEATURES = (
    "central.requests",
    "central.measurement",
    "central.program_renewal",
    "central.renewal_freshness",
    "central.revocation",
)
"""What a central executor of this release takes (ADR-538 steps P2 and P4; the hub's
`agent_hub.central.store.FEATURES`): the device requests that need a credential (`claude.login`, `credential.check`,
`mailbox.check`), the measurement and renewal of subscriptions, the pending renewals of either kind a runner device
hands over (`agent_runner.central.renewals`; an executor without `central.program_renewal` takes every one for the
first kind, so the hub hands it none of the second, `agent_hub.central.renewals`), the check that no older access token
is written over a newer one of the same refresh token (`central.renewal_freshness`: `quota.renewal.outdated`, made by
`quota.renewal` and `quota.program_renewal` before every write into a record that changed meanwhile; the hub hands a
renewal it opened again only to such an executor), and the revocation of the GitHub
tokens the runner devices minted (`agent_runner.central.minted`). A capability of the release, announced by every
runner of it: the hub gives a device those functions only while a valid central certificate names it
(`agent_hub.central.store.serving`), so the announcement alone makes no device a central executor (ADR-820 section
3)."""
RENEWAL_HEADER = "Agent-Renewal-Features"
RENEWAL_FEATURES = ("central.program_renewal", "central.renewal_freshness")
"""What this runner names in every request of its hub client (`sync.runtime.build`): the hub decides by the request
which handed renewals it lists and which one a sender may write itself (`agent_hub.device.features.asking`). The live
channel alone does not tell it: after a rollback the older runner asks before its channel announces what it takes.
An older hub ignores the header."""
RELAY_FEATURES = ("central.relay", "central.secrets")
"""The central model relay (ADR-538 section 3a) and the operator's secrets sealed to the executor (section 5, read only
by the relay's task): a capability report, announced only while the installation can serve them - `RELAY_URL` and
`RELAY_LISTEN` set (`agent_runner.relay.tasks.configured`) - so the hub never names `relay` or `secrets` for an
executor that cannot serve them; like `CENTRAL_FEATURES`, the hub uses them only for a device a valid central
certificate names."""
CENTRAL_HOST = "host.central_executor"
"""Announced by the central executor's Linux host (`Config.container_host`, ADR-538 sections 1 and 2): a VM on the hub
host that provides no VM for sessions and is never a runner device. The hub leaves such a device out of the platform's
device list and its totals (`agent_hub.platform.fleet`, the owner's words of 2026-12-21: "in der geräteliste hat eine
vm nichts verloren"). A fact of the installation that the runner only reports (rule E-76)."""
LOGIN_FEATURES = ("subscriptions", "subscriptions.parallel")
"""The features that bring subscription logins to this device (the hub's purposes `subscription_login`,
`subscription_parallel` and `subscription_screen`, `agent_hub.requests.purposes`), and with them the mailbox check of a
subscription (`mailbox.check {subscription_id}`, chosen by `subscription_parallel`)."""
LOGIN_CLI_MISSING = "login.cli_missing"
"""Announced instead of `LOGIN_FEATURES` while the login program is missing (`login_ready`): the hub then chooses
another device for a login, and the clients name the cause (`login_cli_missing`) when no device can serve it."""


def login_ready(context: Any) -> bool:
    """Whether the login program (`LOGIN_ARGV`, 05-runner.md section 11.2) resolves in the daemon's `PATH` exactly as a
    login would start it (`login.relay.resolve`): the program and the lookup of the doctor check `login_cli`, so the
    announcement and that check never disagree (`SUBSCRIPTION_LOGIN_ARGV` starts the same program by default, `claude`;
    a test double may replace `LOGIN_ARGV` alone, as the end-to-end tests do). Production 2026-12-07: a device without
    Claude Code on its host announced `subscriptions`, the hub chose it, and every login there ended at once with
    `login_cli_failed`. A context without the login settings (no `config`) has nothing to check."""
    argv = getattr(getattr(context, "config", None), "login_argv", None)
    if not argv:
        return True
    from agent_runner.login import relay  # noqa: PLC0415 - the login area is loaded only when a check is due

    env = getattr(getattr(context, "host", None), "env", None) or {}
    try:
        relay.resolve(tuple(argv), str(env.get("PATH", "")))
    except relay.LoginFailed:
        return False
    return True


PROGRAM_LOGIN = "login.program"
"""Announced while this device runs the second agent program's subscription login (`program.login`, the owner decision
of 2026-12-14; `program_login_ready`, only where the first program's login is offered too): the hub offers the purpose
`program_login` only to such a device and stores a `program.login` only for it
(`agent_hub.device.features.PROGRAM_LOGIN`), a central executor included. Every runner that knows the login announces
`login.program_options` (`FEATURES`), so a device that announces that one without `login.program` says that a login
program is missing there, as `LOGIN_CLI_MISSING` says it of the first: the clients name the same cause
(`login_cli_missing`). A feature of its own would make one more device differ from another (KONZEPT E-78)."""
PROGRAM_LOGIN_KIND = "program.login"


def program_login_ready(context: Any) -> bool:
    """Whether this device runs `program.login`: only where the first program's login is offered too (`login_ready`:
    the login takes the first program's paths only, ADR-1027 amendment decision A, so a stripped device announces
    neither), the login area registers its handler (`login.requests.HANDLERS`) and the program's login command
    (`config.PROGRAM_LOGIN_ARGV`, fixed in the code: the absolute path of the pinned build the installation puts on the
    host, never a device setting and never looked up in the daemon's `PATH`) resolves exactly as the login starts it
    (`login.relay.resolved`, the lookup of the doctor check `program_login_cli`). A context without the daemon
    configuration (no `config`) runs no login."""
    if getattr(context, "config", None) is None or not login_ready(context):
        return False
    from agent_runner.login import relay  # noqa: PLC0415 - the login area is loaded only when a check is due
    from agent_runner.login import requests as login_requests  # noqa: PLC0415

    if PROGRAM_LOGIN_KIND not in login_requests.HANDLERS:
        return False
    env = getattr(getattr(context, "host", None), "env", None) or {}
    return relay.resolved(runner_config.PROGRAM_LOGIN_ARGV, str(env.get("PATH", ""))) is not None


def features(context: Any) -> tuple[str, ...]:
    """`FEATURES` and the GitHub ways set up on this device (KOR-65): `github.device_flow` - a device flow (the OAuth
    App or the GitHub App) has its client ID; `github.oauth_app` - the OAuth App's (its token reaches every
    repository of the account; the web sends the step "connect" of a held operation only to such a device);
    `github.operator` - the operator's GitHub account is configured (users approved for it connect without a device
    flow, ADR-053). While the login program is missing
    (`login_ready`) `LOGIN_FEATURES` give way to `LOGIN_CLI_MISSING`; the check runs at every connection and after
    every heartbeat (`WsClient._heartbeats`), so a device announces the logins again within one heartbeat after the
    program was installed. `PROGRAM_LOGIN` follows while the second program's login runs here (`program_login_ready`,
    checked at the same moments, only together with the logins of `LOGIN_FEATURES`, a central executor included).
    `CENTRAL_HOST` follows on the central executor's Linux host (`Config.container_host`), which the hub lists in no
    device list, and `DEVICE_WORK` is left out there: it runs no VM (ADR-538 sections 1 and 4c). `RELAY_FEATURES` follow
    while the installation can serve the relay
    (`relay.tasks.configured`), and `CENTRAL_FEATURES` close the list on every device: the hub gives a device those
    functions only while a valid central certificate names it (ADR-538 section 1)."""
    config = getattr(context, "config", None)
    found = list(FEATURES)
    if not login_ready(context):
        found = [name for name in found if name not in LOGIN_FEATURES] + [LOGIN_CLI_MISSING]
    if program_login_ready(context):
        found.append(PROGRAM_LOGIN)
    oauth = getattr(config, "github_oauth_client_id", None)
    if oauth or getattr(config, "github_client_id", None):
        found.append(DEVICE_FLOW)
    if oauth:
        found.append(OAUTH_APP)
    if getattr(config, "operator_github_token_file", None) is not None:
        found.append(OPERATOR_GITHUB)
    if getattr(config, "container_host", False):  # never a runner device: the hub lists it in no device list
        found = [name for name in found if name not in DEVICE_WORK] + [CENTRAL_HOST]
    from agent_runner.relay.tasks import configured  # noqa: PLC0415 - the relay's task imports the model area

    if configured(context):
        found.extend(RELAY_FEATURES)
    from agent_runner.central import buildrun, builds  # noqa: PLC0415 - the central area imports the sync area

    if buildrun.configured(context):
        found.append(builds.FEATURE)  # ADR-538 section 4c point 9: the archive channel is set up
    if buildrun.socket_ready(context):
        found.append(builds.SOCKET_FEATURE)  # section 4c point 11: the secrets socket of the external rules
    found.extend(CENTRAL_FEATURES)
    return tuple(found)


RUNTIME_FEATURES = {"codex_app_server": CODEX_APP_SERVER, "antigravity_cli": ANTIGRAVITY_CLI}
"""`build.json` attestation key of a further agent program (`golden.RUNTIMES`) -> its device runtime feature."""


def attested_runtimes(document: object, ready: records.GoldenRef, source: golden.Source) -> tuple[str, ...]:
    """The runtime features whose pinned attestation the exact ready golden's host receipt carries (carried over from
    #431 by joshuakrueger-dfx, ADR-1027): the receipt must name the ready golden's version and Lima name, and each
    program's entry must equal `golden.attestation` for the checkout's current pins - a stale or other entry
    announces nothing. ADR-021: the receipt must also name the program, with exactly that attestation, among those
    whose attack-suite gate passed (`golden.ATK_PASSED`, set by the build from the release's gate record
    `images/atk-gate.json`) - a fact of the release, never the device's choice (E-76)."""
    if not isinstance(document, dict) or document.get("version") != ready.version:
        return ()
    if document.get("lima_name") != ready.lima_name:
        return ()
    build = document.get("build")
    if not isinstance(build, dict):
        return ()
    found_gate = build.get(golden.ATK_PASSED)
    gate: dict[str, Any] = found_gate if isinstance(found_gate, dict) else {}
    found: list[str] = []
    for runtime in golden.RUNTIMES:
        expected = golden.attestation(runtime, source.versions)
        if (
            expected is not None
            and build.get(runtime.attestation) == expected
            and gate.get(runtime.attestation) == expected
        ):
            found.append(RUNTIME_FEATURES[runtime.attestation])
    return tuple(found)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


async def connection_features(context: Any) -> tuple[str, ...]:
    """Features for one live connection: `features`, and `agent.codex-app-server` / `agent.antigravity-cli` only while
    the current ready golden's host receipt attests the pinned program (`attested_runtimes`) - an announcement of what
    this device can run, never a choice: which program a task runs is the hub's decision (ADR-1027, E-76). Receipt
    metadata that cannot be read means no program is attested; it never blocks the socket."""
    found = await asyncio.to_thread(features, context)
    config = getattr(context, "config", None)
    pool = getattr(context, "pool", None)
    if config is None or pool is None:
        return found
    try:
        ready = await records.ready_golden(pool)
        if ready is None or ready.version != Path(ready.version).name:
            return found
        source = await asyncio.to_thread(golden.load_source, config.golden_template)
        document = await asyncio.to_thread(_read_json, config.home / "golden" / f"{ready.version}.json")
        return (*found, *attested_runtimes(document, ready, source))
    except Exception:
        return found


def name_headers(name: str | None) -> dict[str, str]:
    """The header `Agent-Device-Name` with the percent-encoded proposal (none without one)."""
    proposal = hardware.clean(name)
    return {} if proposal is None else {NAME_HEADER: quote(proposal, safe="")}


def host_headers(host: str | None) -> dict[str, str]:
    """The header `Agent-Host-Name` with the percent-encoded first label of the host name (none without one, for an
    empty one or `localhost`; ADR-3033)."""
    label = None if host is None else hardware.host_name(lambda: host)
    return {} if label is None else {HOST_HEADER: quote(label, safe="")}


HEARTBEAT_S = 15.0
EARLY_BEAT_S = 0.25
STABLE_S = 30.0
OPEN_TIMEOUT_S = 10.0
MAX_FRAME_BYTES = 64 * 1024
EMPTY_CAPACITY = {
    "vm_memory_budget_mib": 0,
    "vm_memory_used_mib": 0,
    "pool_ready": 0,
}


HINT_BUFFER = 256
"""Hints that may wait for their handler, as many as the hub's buffer for the socket (`agent_hub.stream.ws`)."""
OVERFLOW_HINT = '{"type":"reconcile"}'
"""What stands for the hints that waited beyond `HINT_BUFFER`: the device pulls its whole state, as after the hub's
own overflow."""
MAX_LIST_ITEMS = 1000
"""Items per list of one heartbeat frame (`contracts/ws/device/heartbeat.json`, the hub's `stream.ws`)."""
SPLIT_LISTS = ("sessions", "vms")
LOAD_KEYS = ("cpu_use_pct", "memory_use_pct")
"""The load measurement in a heartbeat's capacity (`vm.hostload`, ADR-819 section 2; the hub's
`agent_hub.scheduler.core.LOAD_KEYS`): one measurement per heartbeat, so only its first frame carries it. The hub's
watchdog relies on that: a frame with the measurement proves to it that every frame of the regular heartbeat before
arrived (`agent_hub.stream.presence.BACK`), and a measurement in a later frame would let it end sessions at work."""
UNKNOWN_WHEN_FAILED = frozenset({"sessions"})
"""The fields of a heartbeat that are null when their section fails (`WsClient.heartbeat_frame`). The hub does not use
the list of VMs, so that one stays empty."""


def split_heartbeat(frame: Mapping[str, object]) -> list[str]:
    """The heartbeat as one or more complete frames (module docstring): each carries the same capacity and its share of
    `sessions` and `vms`, in order, at most `MAX_FRAME_BYTES` bytes and `MAX_LIST_ITEMS` items per list. The load
    measurement of the capacity (`LOAD_KEYS`) is in the first frame only: the hub stores a measurement for every frame
    that carries one, and takes the heartbeat before for complete with it. A list that is unknown (null) is null in
    every frame."""
    unknown = [name for name in SPLIT_LISTS if name in frame and frame[name] is None]
    base = {**frame, **{name: [] for name in SPLIT_LISTS}, **dict.fromkeys(unknown)}
    capacity = base.get("capacity")
    later = dict(base)
    if isinstance(capacity, Mapping):
        later["capacity"] = {key: value for key, value in capacity.items() if key not in LOAD_KEYS}
    base_size = len(_dumps(base))
    frames: list[dict[str, list[object]]] = []
    current: dict[str, list[object]] = {name: [] for name in SPLIT_LISTS}
    size = base_size
    for name in SPLIT_LISTS:
        items = frame.get(name)
        for item in items if isinstance(items, list) else []:
            added = len(_dumps(item)) + (1 if current[name] else 0)
            if (size + added > MAX_FRAME_BYTES or len(current[name]) >= MAX_LIST_ITEMS) and size > base_size:
                frames.append(current)
                current, size = {key: [] for key in SPLIT_LISTS}, base_size
                added = len(_dumps(item))
            current[name].append(item)
            size += added
    frames.append(current)
    return [
        _dumps({**(later if index else base), **share, **dict.fromkeys(unknown)}) for index, share in enumerate(frames)
    ]


def _dumps(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


class Socket(Protocol):
    def __aiter__(self) -> AsyncIterator[str | bytes]: ...

    async def send(self, message: str) -> None: ...


Connector = Callable[[str, Mapping[str, str]], AbstractAsyncContextManager[Socket]]


class _NoRedirect(_ws_connect):
    """`websockets` connect that treats every redirect as a failed handshake."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def websocket_connect(url: str, headers: Mapping[str, str]) -> AbstractAsyncContextManager[Socket]:
    """Open the hub socket: no redirects, no proxy, no compression, frames of at most 64 KiB."""
    return _NoRedirect(
        url,
        additional_headers=dict(headers),
        open_timeout=OPEN_TIMEOUT_S,
        max_size=MAX_FRAME_BYTES,
        compression=None,
        proxy=None,
    )


REFUSED_CODE = 1008
"""The close code of a hub that got a frame it does not take (`agent_hub.stream.ws.POLICY`)."""


def _refused(task: asyncio.Future[Any]) -> bool:
    """Whether the task of a socket ended because the hub closed it with `REFUSED_CODE`."""
    error = task.exception() if task.done() and not task.cancelled() else None
    return isinstance(error, ConnectionClosed) and error.rcvd is not None and error.rcvd.code == REFUSED_CODE


class WsClient:
    def __init__(
        self,
        *,
        context: Any,
        signer: Signer,
        ws_base_url: str,
        handlers: Mapping[str, Callable[..., Any]],
        hooks: Mapping[str, list[ConnectHook]],
        sections: Mapping[str, HeartbeatSection],
        pusher: Pusher,
        log: TextIO,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        backoff: Backoff | None = None,
        connect: Connector = websocket_connect,
        device_name: Callable[[], str | None] = hardware.suggestion,
        host_name: Callable[[], str | None] = hardware.this_host_name,
    ) -> None:
        self.context = context
        self.signer = signer
        self.url = ws_base_url + WS_TARGET
        self.handlers = dict(handlers)
        self.hooks = {phase: list(items) for phase, items in hooks.items()}
        self.sections = dict(sections)
        self.pusher = pusher
        self.log = log
        self.clock = clock
        self.sleep = sleep
        self.backoff = backoff or Backoff()
        self.connect = connect
        self.device_name = device_name
        self.host_name = host_name
        self._name_headers: dict[str, str] | None = None
        self.connects = 0
        # True while a socket is open (metric `agent_runner_device_hub_connected`, RUN-15).
        self.connected = False
        self.announced: tuple[str, ...] = ()
        """The features the current connection announced (`run`, `_heartbeats`)."""
        self._beat = asyncio.Event()
        self._due: float | None = None
        """The `clock` time the next regular heartbeat is due at (`_heartbeats`); None before the first one. Kept over
        reconnects, so a new connection does not measure the load again before its 15 s are over."""

    def beat_soon(self) -> None:
        """Send the next heartbeat now instead of at the end of the period (module docstring). It is an early
        heartbeat: it carries no load measurement and does not move the regular one."""
        self._beat.set()

    async def name_headers(self) -> dict[str, str]:
        """`name_headers` of the hardware name, determined on the first connect (a failure counts as unknown)."""
        if self._name_headers is None:
            try:
                name = await asyncio.to_thread(self.device_name)
            except Exception as exc:
                self.line(f"device_name_failed error={type(exc).__name__}")
                name = None
            self._name_headers = name_headers(name)
        return self._name_headers

    async def host_headers(self) -> dict[str, str]:
        """`host_headers` of the host name, read again for every connection (a renamed computer reports its new name
        with its next connection); a failure counts as unknown."""
        try:
            host = await asyncio.to_thread(self.host_name)
        except Exception as exc:
            self.line(f"host_name_failed error={type(exc).__name__}")
            host = None
        return host_headers(host)

    async def announcement(self) -> tuple[str, ...]:
        """`connection_features` of the context: `features` is computed in a thread, because `login_ready` looks the
        login program up in the file system, which never runs on the event loop."""
        return await connection_features(self.context)

    def line(self, text: str) -> None:
        self.log.write(f"runner.sync {text}\n")
        self.log.flush()

    async def heartbeat_frame(self, regular: bool = True) -> dict[str, object]:
        """The heartbeat from the registered sections. `regular`: it is the heartbeat of the 15 s period, not an early
        one (`beat_soon`); a section marked `timed` is told, the others are asked as always. A section that fails leaves
        its field as it is without one, or null where the hub acts on it (`UNKNOWN_WHEN_FAILED`)."""
        frame: dict[str, object] = {"type": "heartbeat", "capacity": dict(EMPTY_CAPACITY), "sessions": [], "vms": []}
        for name, section in sorted(self.sections.items()):
            try:
                if section.timed:
                    frame[name] = await section.provide(self.context, regular)
                else:
                    frame[name] = await section.provide(self.context)
            except Exception as exc:
                self.line(f"heartbeat_section_failed field={name} error={type(exc).__name__}")
                if name in UNKNOWN_WHEN_FAILED:
                    frame[name] = None
        return frame

    async def _heartbeats(self, socket: Socket) -> None:
        """Heartbeats until the announcement of this connection no longer holds (`features`, for example the login
        program was installed or removed): then the session ends, and the next connection announces the new set.

        A heartbeat is the regular one when the period since the previous regular one is over (`_due`; the first one
        of the daemon is regular); every other one is early (`beat_soon`) and leaves `_due` where it is, so the
        regular heartbeat - the one that measures the load - comes every `HEARTBEAT_S` whatever is sent in between."""
        elapsed = False
        while True:
            self._beat.clear()
            now, due = self.clock(), self._due
            regular = elapsed or due is None or now >= due
            if due is None or regular:
                due = self._due = now + HEARTBEAT_S
            for frame in split_heartbeat(await self.heartbeat_frame(regular)):
                await socket.send(frame)
            elapsed = await self._next_beat(HEARTBEAT_S if regular else max(due - self.clock(), 0.0))
            if await self.announcement() != self.announced:
                self.line("features_changed")
                return

    async def _next_beat(self, period_s: float = HEARTBEAT_S) -> bool:
        """Wait for the next heartbeat: the rest of the period (`period_s`) or `beat_soon`, whichever comes first.
        True when the period is over - the next heartbeat is the regular one -, False for an early one, which waits
        `EARLY_BEAT_S` first."""
        period = asyncio.ensure_future(self.sleep(period_s))
        early = asyncio.ensure_future(self._beat.wait())
        try:
            await asyncio.wait((period, early), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in (period, early):
                waiter.cancel()
            await asyncio.gather(period, early, return_exceptions=True)
        if not period.cancelled():
            return True
        await self.sleep(EARLY_BEAT_S)
        return False

    async def _hooks(self, phase: str) -> None:
        for hook in self.hooks.get(phase, []):
            try:
                await hook.run(self.context)
            except Exception as exc:
                self.line(f"connect_hook_failed name={hook.name} error={type(exc).__name__}")

    async def on_connect(self) -> None:
        """Record the connect time, then reconcile, push the outbox, pull (03-api.md section 6.2)."""
        async with self.context.pool.connection() as conn:
            await outbox.set_state(conn, outbox.WS_LAST_CONNECT, format_time(self.signer.wall()))
        await self._hooks("reconcile")
        try:
            await self.pusher.drain()
        except SyncFatal as fatal:
            self.line(f"connect_push_stopped code={fatal.code}")
        except HubRefusal as refusal:
            self.line(f"connect_push_refused error={refusal.code}")
        except HubTransportError as error:
            self.line(f"connect_push_failed reason={error.reason}")
        await self._hooks("pull")

    async def _receive(self, socket: Socket) -> None:
        """Read the socket from the start, also while the connect hooks run (`on_connect`): a pull of many minutes
        never leaves the keepalive's pong unread (ADR-538 section 6a). The hints that wait (`_take`) are dispatched in
        arrival order once the hooks are done; a failure of the hooks or of the dispatch ends the connection as
        before."""
        pending: asyncio.Queue[str | bytes] = asyncio.Queue()
        worker = asyncio.ensure_future(self._dispatch_all(pending))
        reader = asyncio.ensure_future(self._read(socket, pending))
        try:
            done, _ = await asyncio.wait((worker, reader), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (worker, reader):
                task.cancel()
            await asyncio.gather(worker, reader, return_exceptions=True)
        for task in done:
            task.result()

    async def _read(self, socket: Socket, pending: asyncio.Queue[str | bytes]) -> None:
        """The frames of the socket into `pending` until it ends (`_receive`)."""
        async for message in socket:
            if isinstance(message, str) and message.startswith(RUN_FRAME):
                # a frame of a placed run's stream: to its end at once, never behind the hints (ADR-1776)
                try:
                    frame = json.loads(message)
                except ValueError:
                    continue
                if isinstance(frame, dict):
                    channel_for(self.context).deliver(frame)
                continue
            # the socket is read on while a hook or a handler waits; what waits beyond `HINT_BUFFER` becomes one
            # `reconcile`
            if pending.qsize() >= HINT_BUFFER:
                while not pending.empty():
                    pending.get_nowait()
                self.line(f"hints_overflow buffer={HINT_BUFFER}")
                await self._take(OVERFLOW_HINT, pending)
            await self._take(message, pending)

    async def _take(self, message: str | bytes, pending: asyncio.Queue[str | bytes]) -> None:
        """Run the handler of a hint that only wakes a task now, keep every other hint for `_dispatch_all`."""
        if runs_at_once(self.handlers, message):
            await dispatch(self.handlers, self.context, message, self.log)
        else:
            pending.put_nowait(message)

    async def _dispatch_all(self, pending: asyncio.Queue[str | bytes]) -> None:
        """The connect hooks (`on_connect`), then the hints of the socket one after the other, in arrival order
        (`_receive`)."""
        await self.on_connect()
        while True:
            await dispatch(self.handlers, self.context, await pending.get(), self.log)

    async def _session(self, socket: Socket, stopping: asyncio.Event) -> None:
        self.connected = True
        channel = channel_for(self.context)
        channel.plain = self.url.startswith("ws://")
        channel.attach(socket.send)
        tasks = [
            asyncio.ensure_future(self._heartbeats(socket)),
            asyncio.ensure_future(self._receive(socket)),
            asyncio.ensure_future(stopping.wait()),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.connected = False
            channel.detach(refused=any(_refused(task) for task in tasks))
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for task in done:
            task.result()

    async def run(self, stopping: asyncio.Event) -> None:
        """Keep the socket connected until `stopping`."""
        while not stopping.is_set():
            started: float | None = None
            named = {**await self.name_headers(), **await self.host_headers()}
            signed = self.signer.sign("GET", WS_TARGET, b"")
            try:
                self.announced = await self.announcement()
                headers = {
                    **signed.headers,
                    FEATURES_HEADER: ",".join(self.announced),
                    VERSION_HEADER: str(RUNNER_VERSION),
                    **commit_headers(RELEASE_COMMIT),
                    **named,
                }
                async with self.connect(self.url, headers) as socket:
                    started = self.clock()
                    self.connects += 1
                    self.line(f"ws_connected count={self.connects}")
                    await self._session(socket, stopping)
                self.line("ws_closed")
            except ConnectionClosedOK:
                # the hub closed normally; a heartbeat sent at that moment sees it first (not a failure)
                self.line("ws_closed")
            except (OSError, TimeoutError, WebSocketException) as exc:
                self.line(f"ws_failed error={type(exc).__name__}")
            if started is not None and self.clock() - started >= STABLE_S:
                self.backoff.reset()
            if stopping.is_set():
                return
            await self.sleep(self.backoff.next())
