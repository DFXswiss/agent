"""The feature switches of the hub per environment (ADR-906 section 11, the pattern of ADR-871 section 6).

`features.json` next to this module is the versioned file: per feature one switch per environment (`dev`, `stg`,
`prd` of ADR-758, and `local` for a hub outside the three). Switching a feature on in an environment is a one-line
change of that file in a pull request; an environment follows its branch, so the release pull requests carry the switch
along `develop` -> `staging` -> `main`. Nothing else switches a feature: no environment variable, no setting of a
device, no client (KONZEPT E-50, E-71) - the hub reads the file at its start and is the switch.

- The environment of a hub comes from the host of its public URL (`AGENT_HUB_PUBLIC_URL`) by the rule of ADR-758
  section 1: `dev-<service>.<zone>` is `dev`, `stg-<service>.<zone>` is `stg`, any other DNS name is `prd`, and a host
  that is no DNS name with a zone (`localhost`, an address: development and the test suites) is `local`.
  `environment_of` is the twin of `agent_runner.github.approval_policy.environment_of`, which the hub cannot import;
  both are tested against `contracts/vectors/environment/hosts.json`. The one difference: the approval gate runs
  nowhere outside the three environments (None there), while a product feature needs a defined value (`local`).
- **Production relies on its DNS host** (the decision of ADR-906 section 11): a feature that is on
  for `local` and off for `prd` is off in production only because the production hub's public URL names a DNS host
  with a zone. `agent_hub.config.parse_public_url` refuses an address as the public URL, and a single-label name
  such as `localhost` is the one kind of host that reads as `local`; a production hub is never given one.
- Every form error is `FeaturesInvalid` and stops the hub's start (`agent_hub.config.load_config`): a file that does
  not load switches nothing on by accident.
- `Switches` is what one hub process holds (`HubConfig.features`): its environment and the features that are on.
  A route declares its feature (`HubRouter`, `feature=`); the app is built without the routes of a feature that is
  off (`agent_hub.http.routing.served_routes`, `agent_hub.app.create_app`), so such a route does not exist for anybody
  and its path is answered like any unknown one (`404 not_found` for every method and whatever the query, or by a
  later route that matches it). A route that stays also declares which of its query parameters belong to a feature
  (`query_features`): while the feature is off they are no parameters of the route, and the pipeline refuses them
  like any unknown one before the route runs (`agent_hub.http.routing.off_parameters`,
  `agent_hub.http.pipeline.check_query`). A task field declares its feature (`agent_hub.tasks.fields.TaskField`), a
  sealed
  event kind is listed with its feature in `KIND_FEATURES`, and any other
  code asks `context.config.features.enabled(<feature>)`. `GET /v1/config` publishes the switches (`features`): the
  web client and the agent tool read them there and hold none of their own (the tool with its signed request, inside
  a session through the relay: `agent_platform.work`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

SCHEMA = "features/v1"
PATH = Path(__file__).with_name("features.json")
LOCAL = "local"
ENVIRONMENTS = ("dev", "stg", "prd", LOCAL)
WORK_MANAGEMENT = "work_management"
DEVICE_RETIREMENT = "device_retirement"
"""A platform operator retires a device that will not return (ADR-1006): the route of `agent_hub.platform.retire`."""
REPO_OVERVIEW = "repo_overview"
"""The central repository overview (ADR-1035)."""
WORKSPACE_USAGE = "workspace_usage"
"""The token use per hour of a whole workspace (ADR-896 section 8): the route `GET /v1/orgs/{org}/usage/hours` and the
bar chart that reads it. The recording of `hub.token_usage` is not behind it: it only adds rows, and a period switched
on later must already have its history."""
COST_MONITORING = "cost_monitoring"
"""The cost monitoring of an organization (ADR-1010 section 6): its two routes `GET /v1/orgs/{org}/costs` and
`GET /v1/orgs/{org}/costs/people/{user}`. The recording of `hub.cost_hour` is not behind it."""
AI_VALUE = "ai_value"
"""The AI value overview of an organization (ADR-1164 section 6): its three routes `GET /v1/orgs/{org}/costs/value`,
`GET /v1/orgs/{org}/costs/value/settings` and `PUT /v1/orgs/{org}/costs/value/settings`. It reads the tables of the
cost monitoring but does not depend on the switch `cost_monitoring`; its settings tables exist whatever the switch."""
MULTI_AGENT = "multi_agent"
"""The agent programs, provider families and access kinds of a task (ADR-1027, `agent_hub.agents.combinations`): while
it is off every task runs as before - no combination is stored or answered, its routes do not exist, no device is
asked for a program's runtime and its request fields are refused (another program than the first one with
`409 combination_unavailable`, `agent_hub.agents.pinning.refused_fields`)."""
TASK_HANDLING = "task_handling"
"""The choice of a task's handling and the organization's role models (ADR-1012 section 6)."""
DIRECT_MESSAGES = "direct_messages"
"""Members write to each other end-to-end encrypted (ADR-1050): the routes of `agent_hub.directmessages`."""
MILESTONES = "milestones"
"""Dated goals decided by pull requests and checklist items (ADR-1049): the routes of `agent_hub.milestones`, its job,
the operation types `milestone.*` and the sealed kinds `milestone.profile` and `milestone.item`."""
MAC_BOOKING = "mac_booking"
"""A dedicated Mac is booked by a workgroup for at least 24 hours and moved between its sessions (ADR-1106): the
booking decisions of the registration of `mac.request` and `mac.release` (`agent_hub.macbooking.registration`), the
device-state section `mac_bookings` and the routes of `agent_hub.macbooking`. While it is off a Mac is ordered per task
or session as ADR-325 built it; bookings made while it was on keep their rows and charges."""

REFERRAL = "referral"
"""Referral credit (ADR-1104, rule E-85): the settle records what a referred customer's VM charges earn for the
referrer, whose own settle books it (`agent_hub.billing.referral`). The relation of an invitation and the purchased
and other credit of every organization are recorded whatever the switch: a period switched on later must already know
them."""
START_NET_FREE = "start_net_free"
"""The start page of the web client (`/o/:org`) shows the net free figure of the subscription "DFX Workspace", its
course and the numbers of the situations without a single task instead of the situation view. The hub only publishes
the switch: no route, field or sealed event kind is behind it, and the page reads the routes of "My subscriptions" and
the counters of the situation view (`GET /v1/me/attention/summary`) that answer whatever the switch."""
TASK_GLANCE = "task_glance"
"""The task at a glance (contracts/changes/TASK-GLANCE.md): the route `GET /v1/tasks/{task}/glance`, the job
`glance.stages` that checks the stages of the merged core pull requests at GitHub, the `glance` of
`agent-platform task show` and the page that reads it."""
VM_CLASSES = "vm_classes"
"""The organization rule of the device classes (ADR-1085 D12, D15): a device of a class that is not sold serves only the
workgroups of the organization that owns it (`agent_hub.scheduler.load.class_allows`). While it is off such a device
serves every workgroup assigned to it, as before the classes. Not behind it: the classes themselves - the class of a
device, the sizes, RAM and disk, the device state, the prices - and the rule that a device's class must offer the
session VM size (a device without a class takes nothing), which moves no organization."""
DEVICE_CAPACITY_CHARTS = "device_capacity_charts"
"""The two charts of the monitoring page (08-monitoring.md section 6.3): the routes `GET /v1/monitoring/capacity` and
`GET /v1/monitoring/runner-usage` of `agent_hub.monitoring.capacity`. They only read the stored samples and rollups,
so nothing is recorded behind the switch."""
PULLS_STALE_BY_PERSON = "pulls_stale_by_person"
"""The open pull requests older than 24 hours per responsible person (contracts/changes/PR-STALE-BY-PERSON.md): the
hub's responsible person on every row of a workgroup's link list (`person_id`), in the link of the answer of a new link
(`POST .../pr-links`) and in the answer of a link's person (`PUT .../assignee`), and `stale_people` on the first page
of a workgroup's open list (`agent_hub.contexts.store`), which the page "Pull requests" shows at its figure "Older than
24 h" and `agent-platform pr list --by-person` prints. Off, the hub answers as before; nothing is recorded behind the
switch."""
START_DEVICE_CAPACITY = "start_device_capacity"
"""The device capacity on the start page and the used device capacity per hour (ADR-1291): the route
`GET /v1/monitoring/runner-hours` of `agent_hub.monitoring.runner_hours`, and in the web client the chart "Net free over
time" of the devices below the one of the subscriptions on the start page and the two hourly charts there and on the
monitoring page. The recording of `hub.runner_usage_hour`, `hub.runner_usage_hour_kind`,
`hub.runner_usage_person_hour`, `hub.runner_usage_person_day` and `hub.ci_vm` is not behind it: it only adds rows, and
a period switched on later must already have its history."""
AUTO_FIX_CONFLICTS = "auto_fix_conflicts"
"""The hub orders the fix of a confirmed merge conflict of a linked pull request as priority 1 (ADR-1088,
`agent_hub.autofix`): while it is off no route, field, notification kind or event kind of it exists, and the watch of
ADR-608 works as before."""
COORDINATOR_BASE_MERGE = "coordinator_base_merge"
"""The hub prepares the base merge of a pull request of the working mode `coordinator` (ADR-1469,
`agent_hub.coordinator.basemerge`): its reader lists the files both sides changed since the merge base of a conflicting
head, and the conflict job names them with the steps that avoid the known refusals. It acts only for tasks in the mode;
while it is off the reader reads nothing of it and the conflict job is that of ADR-1417."""
URGENCY_QUOTA_PAUSE = "urgency_quota_pause"
"""Tasks pause by their urgency while the free subscription quota of their organization is low (ADR-1148): the hold of
`agent_hub.urgency.rule` over the access order, the hold of a task and the count of "My subscriptions". While it is off
the hub holds nothing, the next look releases every open hold, and no answer names a hold."""
COORDINATOR_REVIEW_CARRY = "coordinator_review_carry"
"""The carry-over of Review 1 and Review 2 in the working mode `coordinator` (ADR-1468, `agent_hub.coordinator.carry`):
the hub judges whether a new head of a pull request of a task in the mode has the same own diff as the head of its last
clean review, records the judgement in the mode's driver state, and the machine counts a carried review as the head's.
While it is off, or while `records_decide` is on (then only the record of `agent_hub.pulls.review_carry` carries a
review, ADR-2930), the hub judges nothing and the machine counts no judgement, so it works as ADR-1417 version 1; a
judgement recorded while it was on stays in the driver state and keeps counting for the merge obligation of the head it
names (ADR-1153)."""
COORDINATOR_REVIEW1_SCOPE = "coordinator_review1_scope"
"""The scope of Review 1 of a later round in the working mode `coordinator` (ADR-1476, `agent_hub.coordinator.scope`):
the hub writes the interdiff since the last reviewed head, the touched files and the earlier findings into the mode's
driver state, and the job `review_1` and its fixed prompt name them. While it is off the hub scopes nothing and every
Review 1 reviews the whole diff, as ADR-1417 version 1; Review 2 always does, except the reduced review of a conflict
resolution (ADR-3099)."""
COORDINATOR_CHECK_TRIAGE = "coordinator_check_triage"
"""The coordinator of the working mode `coordinator` triages a red check before it wakes the model (ADR-1467,
`agent_hub.coordinator.checks`): it leaves out the failures of an older head on the head and has a red run re-run once.
Read only for a task in the mode; off, the coordinator reads the checks as ADR-1417 does. No route is behind it."""
COORDINATOR_LIGHT_ON_PUSH = "coordinator_light_on_push"
"""The light checks of a task in the working mode `coordinator` start on push, in parallel with Review 1 (ADR-1478):
the coordinator's Review 1 job names their dispatch and a red light check stops the wait for Review 1, and the hub's
check H4c admits the dispatch of a light check only for a task in the mode (`agent_hub.operations.dispatch`). Off, a
light check starts only through the CI gate after Review 1 (ADR-902). No route is behind it."""
OPEN_PULL_GUARD = "open_pull_guard"
"""No open pull request without a working session (ADR-1517, `agent_hub.openpulls`): the job `openpulls.sweep` wakes
the responsible task of an open pull request of a core repository whose session ended its turn or ended, unless the pull
request waits for a person (`agent_hub.personwaits`), and the device hands the hub's notice of the kind
`pull`. Off, the job orders nothing and no notice of the kind is listed. No route is behind it."""
PULL_PAGE_LINK = "pull_page_link"
"""The address of a pull request's page as the first line of its text (PR-2279, `docs/platform/pull-request-records.md`
"The link at the top of the pull request text"): on, the registration of a `github.create_pull_request` or of a
`github.update_pull_request` that changes the text answers the address without its number for a coordinated repository
(`agent_hub.operations.pullpage`), which the device puts first in the text it writes; the hub's job `pulls.page_link`
puts it first in a text opened or edited on GitHub itself (PR-2319, `agent_hub.pulls.page_link`). Off, the registration
answers nothing of it, and the job notes and writes nothing. No route is behind it."""
PULL_SUPERVISION = "pull_supervision"
"""The hub's supervision of unfinished pull request work (ADR-1490, `agent_hub.supervision`): the job
`supervision.sweep` wakes a main session that ended its turn normally while a pull request its task changed after the
newest input of a person lacks a clean review of its head, and shows the task as `blocked/pulls_unfinished` when that
does not help. Off, the job reads and writes nothing; a wake ordered before is still listed and an escalation still
shows until its task's next input of a person."""
TESTS_IN_RUN_VM = "tests_in_run_vm"
"""Agent tests run in a test VM of `test.run`, not in the development VM (ADR-1594, `agent_hub.sessions.test_rule`):
the device state names the rule `test_rule`, and the runner refuses a `workvm_exec` of a command the rule names with
`params_invalid` and a pointer to `test.run`. Off, the device state names `test_rule` null and the runner checks
nothing. No route is behind it."""
WORK_VM_ONE_CORE = "work_vm_one_core"
"""Ordinary work VMs have exactly one core (ADR-1836, `agent_hub.sessions.work_cap`): the device state names
`work_max_cpus` 1, and the runner starts, resumes for work and admits every ordinary work VM - the task and session VMs
of `workvm.request`, `workvm_exec` and `workvm_browse` and the platform browser - only with that many cores; a larger
size, direct or declared, is refused with `vm_size_invalid`, and a larger ordinary VM that exists takes no new job. The
test VMs of `test.run` and the CI VMs keep their sizes; the Claude session hosts, login VMs and dedicated Macs are not
touched. Off, the device state names `work_max_cpus` null and the sizes are those of the class table. No route is
behind it."""
WORK_VM_ONE_CORE_ALL = "work_vm_one_core_all"
"""Every work VM has exactly one core, held by the hub as well (ADR-2054, the owner's decision of 2026-12-22,
`agent_hub.sessions.work_cap`): the device state names `work_max_cpus` 1 also when `work_vm_one_core` is off; the hub's
admission of work starts (`POST /v1/device/work-start`) refuses a ticket of the kind `work` above one core with the
final answer `impossible` and the reason `cap`, whatever the device asks. The rule does not touch the test VM of one
`test.run` (counted in by a wrong reading of the owner's words, corrected on 2026-12-24), the VM of one CI check (kind
`ci`) or the login VMs. Off, the cap is that of `work_vm_one_core` alone. No route is behind it."""
CI_CHECK_ANYWHERE = "ci_check_anywhere"
"""A CI check whose controller's device has no room runs on another eligible device of the pull request's workgroup with
room (ML-20 of docs/platform/runner-host-inventory.md, ADR-2020 D-2020-14, `agent_hub.ciplace`). It gates only new
placements: the routes `room` and `place` of `agent_hub.ciplace.routes` and the placing of the job `ciplace.place`. Off,
those two routes do not exist and every new check waits on its controller's device as before, while the open
placements still end: the job ends every `requested` one `gone` `unplaced` at once (its source runs it), and `poll`,
`cancel`, `report` and the field `ci_placements` of a device with open placements stay served, so a placed or running
check finishes, is reported and leaves its target's occupancy. The table stays."""
MERGE_REQUESTS = "merge_requests"
"""Merge grants, merge requests, merge managers and the merge freeze of the hub (ADR-1660, `agent_hub.merging`): the
eleven routes of `agent_hub.merging.routes` that name it and the filter `target` of `GET /v1/orgs/{org}/audit`
(owner decision of 2026-12-18). Off, none of them exists; the tables stay. Nothing merges through them while
`merge_executor` is off."""
MERGE_EXECUTOR = "merge_executor"
"""The hub's single merge executor (ADR-1660 sections 4 and 7): the job `merging.execute`. Where it is on, it still
claims nothing until the hub's shared credential provider of the one App of DFX Agent is in place
(`merging.jobs.tokens_of`)."""
HUB_PR_ORCHESTRATION = "hub_pr_orchestration"
"""The shadow of the hub's pull request orchestration (ADR-1661 step 2, `agent_hub.prflow.jobs`): the job
`prflow.shadow` plans the intents of every pull request of the coordinated core repositories and records them in
`hub.core_pull_intent`. It writes nothing on GitHub, tells no device and starts no session. Off, the job reads and
writes nothing. One read-only route is behind it, `GET /v1/orgs/{org}/pr-intents` (`agent_hub.prflow.view`), which
shows the recorded intents and their runs; off, it does not exist. The job reads only the hub's own tables, so it
works alike in every environment on what the environment's own organizations hold."""
HUB_PR_MERGE_HANDOFF = "hub_pr_merge_handoff"
"""Step 4 of ADR-1661 (`agent_hub.prflow.handoff`): while `hub_pr_orchestration` is on too, the job `prflow.shadow`
hands each merge request it has just recorded for a linked feature pull request to the hub's merge queue of ADR-1660
with the origin `coordinator`; the executor revalidates it and merges nothing while `merge_executor` is off. Off, the
job enqueues nothing. No route is behind it."""
HUB_PR_LIVE = "hub_pr_live"
"""Step 5 of ADR-1661 (`agent_hub.prflow.live`): while `hub_pr_orchestration` is on too, the job `prflow.live` carries
out the recorded GitHub writes of the orchestration (the status, back to draft, the dispatch, re-run, cancel and
approval of workflow runs) through the writer the hub's start registered for each pull request's own organization
(`prflow.live.OrgWriters`, `prflow.full_writer`), over that organization's existing installation and its authorized
repository scope; an organization without one is never written for. The hub's own Ready keeps its job `prflow.ready` and
goes through the same writer. Off, the job reads and writes nothing. No route is behind it."""
E93_AGENT_DB_AUTHORITY = "e93_agent_db_authority"
"""KONZEPT E-93, ADR-1869 part 1: the job `evaluation.decide` keeps one stored decision per open pull request of a core
repository in `hub.core_pull_decision`, assessed as the merge executor assesses (`agent_hub.mergepolicy.engine`) and
read only from the Agent DB. The executor is unchanged. Off, the job reads and writes nothing. No route of its own:
only while `pull_decision_read` is on too does the answer of one pull request carry the decision."""
PULL_DECISION_READ = "pull_decision_read"
"""The stored decision of a pull request in the Agent API (docs/platform/pull-request-records.md, "The Agent API";
ADR-1869 part 1): while it and `e93_agent_db_authority` are both on, the answer of
`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` carries the field `decision`, the row of `hub.core_pull_decision` of
that pull request read by its key (`agent_hub.pulls.read.pull`), or null without one. A stored `merge` means that the
pull request's own rules pass and no hub-wide gate is closed, never that a merge request would be merged. With either
off, the answer has no `decision` and the route runs the same statement as before: with `e93_agent_db_authority` off
nothing keeps the rows fresh, and no route reads the table (ADR-1869 section 2.3)."""
MERGE_CRITERIA_HUB = "merge_criteria_hub"
"""The owner's decision D-7 of ADR-1316 for the hub's own merges (ADR-1660 section 5): the workgroup's merge criteria,
protected branches and separate duties live in the device-held workgroup settings, which the hub cannot read. Off, the
executor's assessor fails every request on `merge_criteria`, so the hub merges nothing; on, it applies the workgroup's
own constraints as the hub keeps them (`mergepolicy.engine.HubAssessor.criteria`) and still fails on `merge_criteria`
while it keeps none; the hub's own conditions never stand for them. No route is behind it."""
STEP_CONFIRMATION = "step_confirmation"
"""The person's single-use confirmation of a step of the person (ADR-1750 gap G1, `agent_hub.stepconfirm`): an active
agent of an account with a passkey - a local agent and the hosted orchestrator alike - takes a route of
`agents.scope.ORCHESTRATOR_EXCEPTIONS` (and the trust entry of `POST /v1/orgs/{org}/log`) only with a confirmation the
person gave with a fresh passkey assertion for exactly that request; the three routes of `/v1/me/step-confirmations`
serve the person and the agents. Off, none of the routes exists and the gate is as before: a local agent takes these
steps with its signed request and an agent paired to a session is refused them; rows stored while it was on stay."""
RUN_VM_LIFETIME = "run_vm_lifetime"
"""A test or CI VM lives at most 90 minutes from its allocation (ADR-1849, `agent_hub.sessions.run_lifetime`): the
device state names `run_vm_lifetime` (the bound of 5400 s and its windows),
and the runner ends the setup and the job of a `test.run` or a CI
check by then on the host's clock, bounds the collection of its output and deletes its VM at once. Off, the device state
names it null and the runner works as before. No route is behind it."""
TEST_RUN_FILES = "test_run_files"
"""A `test.run` hands over named result files and takes those of earlier runs of its task (ADR-2488,
`agent_hub.sessions.run_files`): the device state names `test_run_files` (the limits and the time they are kept) and
the runner takes the files out of the run's VM before it deletes it. Off, the device state names it null and a run
that names files is refused. No route is behind it."""
WARM_VM_POOL = "warm_vm_pool"
"""The warm reserve VMs of the devices (ADR-1824): on, a device keeps its warm session VM (`POOL_SIZE`, ADR-009
addendum) and its warm work VMs (`decisions.pool.workvm`) ready before any demand, as before; off, the device state
names `warm_pool` false and a device creates a VM only for a request - it clones, refills and pre-starts no reserve and
gives back the ready reserve VMs it still holds, while goldens, work VM bases and every assigned VM stay. A device state
without the field (an older hub) counts as off. No route is behind it."""
ORG_SUBSCRIPTIONS = "org_subscriptions"
"""Subscriptions owned by an organization (ADR-1892): every active admin of the organization reads its `cred` scope
(the hub stores wraps of it for admins and their agents, `agent_hub.wraps.rules.store_wraps`), writes, logs in again,
changes and removes the organization's subscriptions, sees their cases waiting for a login or check, and moves its own
subscriptions to the organization (the routes of `agent_hub.subscriptions.orgowned`). Off, the hub stores no wrap of
an organization's `cred` scope for a person, an organization's subscription is neither written nor listed, and the
routes do not exist; records stored while it was on stay stored."""
ORG_PROGRAM_SUBSCRIPTIONS = "org_program_subscriptions"
"""An organization stores further subscriptions of the second agent program beside its primary one (ADR-1882, amendment
of 2026-12-24). It guards the creation alone: off, no route stores a new further record - the browser's and the device's
`PUT` of a record by its ID and a `program.login` for a new one refuse it -, while the records stored before are listed,
renamed, logged in again, renewed, logged out and removed, and the primary record is created as before. It goes on only
once every device that holds an organization's credential key announces `model.program_records`
(`agent_hub.device.features.PROGRAM_RECORDS`): an older runner opens the primary record alone. Wherever it
is on, an organization can reach 422 records. At that volume its key is rotated in parts, the hub checks the signatures
before its first request, and the list checks none in its request (`agent_hub.subscriptions.checks`): ADR-1882, "Built:
a limit per program" points 5 to 7. The owner lifted the condition of point 7 for the activation of #2800 (the same
section); `features.json` holds the current values. Where it was never on, an organization holds at most 222 records, so
that volume cannot occur. No route is behind it."""
FLEET_DEVICE_HARDWARE = "fleet_device_hardware"
"""Once the real hardware of every device in the table of the platform overview (contracts/changes/FLEET-HARDWARE.md).
`GET /v1/config` still names it and `features.json` holds its values, but nothing reads it any more: the hub serves
the physical RAM of the sample, `disk_free_bytes` and the disk sums of `hardware_total` whatever the switch says, and
the fleet page shows them whatever it says (06-web.md section 7.6). No route is behind it."""
HEAD_READ_INSTALLATION = "head_read_installation"
"""An organization authorizes one more installation of the same App, on another GitHub account, for the branch head
read of the central builds alone (ADR-1778 section 9, `agent_hub.dfx_app.provider`, "Head read installation"): the
route `PUT /v1/github-identities/{id}/head-read-installation`, the verification of that installation in the job
`dfx_app.verify` and its use by the job `centralbuilds.loop`. Off, the route does not exist, nothing of it is read or
verified and every head read goes through the organization's chosen installation as before; a stored authorization
stays stored and is used by nothing."""
ADMIN_PRIVATE_ACCESSES = "admin_private_accesses"
"""An admin's private organization uses the accesses of the organizations its owner is an active admin of (ADR-1907,
`agent_hub.subscriptions.shared.admin_orgs`): a session of a private organization whose owner is its only active user
member is placed on every subscription the one rule releases for those organizations, the operator's pool they are
granted included, with the same limits and judged by the same figures of the hold by urgency; its use of such a record
is kept in `hub.subscription_usage`; the private organization's own views (its quotas, its figure) follow; the device
state names `subscriptions.admin_private` true, so the runner and the central relay admit such an order through their
own verified logs (`agent_runner.model.hosted.admin_orgs`). Off, nothing of it applies: every statement runs as before,
the device state does not name the field and the runner and the relay check as before. No route is behind it."""
PULLS_ONE_PAGE = "pulls_one_page"
"""The one complete page "Pull Requests" of an organization (ADR-1516 section 9, the owner's order of 2026-12-21): in
the web client `/o/:org/pulls` shows every view of the open pull requests and the workgroup pages lead there, and the
hub takes the query `person` of `GET /v1/workgroups/{wg}/pr-links`, which keeps only the links of that responsible
person in the rows, `counts` and `stale_people` (`agent_hub.contexts.store.list_links`). Off, the query is no parameter
of the route and the pages are as before; nothing is recorded behind the switch."""
PULLS_AGE_FILTER = "pulls_age_filter"
"""The age filter of the one page "Pull Requests" (ADR-1516 section 11, the owner's order of 2026-12-22,
contracts/changes/PULLS-AGE-FILTER.md): the query `age` (`24h`, `3d`, `7d`, `agent_hub.pulls.age`) of
`GET /v1/orgs/{org}/pulls/open-counts`, `.../open-list`, `.../open-history` and `GET /v1/workgroups/{wg}/pr-links`,
which keeps only the pull requests open for longer than that; `GET /v1/orgs/{org}/pulls/open-all` takes `24h`, `3d` or
`7d` as its `age` instead of `day`, `week` and `month` (`agent_hub.pulls.every.PAGE_AGES`), the other set refused at
`/age`. Off, the query is no parameter of the first four routes and `open-all` keeps `day`, `week` and `month`; the
snapshots of the open history count their pull requests per age whatever the switch, as data the hub keeps."""
GITHUB_DELIVERY_LEDGER = "github_delivery_ledger"
"""The ledger of GitHub's deliveries (ADR-2032 package S1, W3 of ADR-1937, `agent_hub.deliveryledger`): the job
`deliveryledger.compare` compares the list of deliveries of every App webhook the hub may list with the stored
deliveries every 30 seconds and writes `hub.gh_hook_health` and `hub.gh_delivery_gap`, and the route
`GET /v1/platform/github-mirror` shows them; by itself it asks GitHub for nothing again - the redelivery is the switch
`github_delivery_redelivery` (S1c). Off, the job sends nothing and writes nothing, and the route does not exist; the
rows written while it was on stay stored."""
GITHUB_DELIVERY_REDELIVERY = "github_delivery_redelivery"
"""The redelivery of the deliveries the ledger found missing (ADR-2032 package S1c, `agent_hub.deliveryledger.ledger`,
step 5): while `github_delivery_ledger` is on too, each pass of the job `deliveryledger.compare` asks GitHub to send a
missing delivery again (`POST /app/hook/deliveries/{id}/attempts`), bounded per pass, per hour and per gap, and records
each ask in `hub.gh_redelivery`. Off, the job asks nothing, as in S1a, and a gap closes `stored` only through a
person's redelivery or `expired` after GitHub's three days; the gaps' due times stay stored. No route is behind it."""
PLACEMENT_FREE_FIGURE = "placement_free_figure"
"""The placement goes by the free figure of the devices (ADR-2020 D-2020-15, package ML-22, KONZEPT E-71 as changed on
2026-12-22, `agent_hub.scheduler.load.free_placement`): among devices of equal occupancy the one with the higher
stored free figure comes first instead of the one with the lower score, while every eligible device has a figure; and
the room of a new session on a device with a figure also holds the work VM of 1 core each session placed there lets
expect, its disk and its RAM. Off, every placement orders and judges the room as before. No route is behind it."""
CHILD_ANYWHERE = "child_anywhere"
"""A subagent's VM is placed by the hub's order alone (ADR-2020 package ML-17, ADR-1774 gap V5, rule E-92,
`agent_hub.operations.placement`, `agent_hub.scheduler.load.child_anywhere`): on, the child of a `subagent.request` goes
to the first usable eligible device with room in the one order of every candidate, its parent's device judged like any
other with no preference and no fallback, and with none it waits without a device until the sweep places it
(`agent_hub.scheduler.reschedule`) or ends it after `agent_hub.sessions.child_retry.OVERDUE`, or its request is denied
`workvm_unavailable` where no device could ever start it, or `limit_exceeded` where its task holds as many sessions
that have not ended as the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` allows or as many first children of the
sessions of its parent's device wait as `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` allows. `PUT /v1/tasks/{task}/placement`
runs no re-run of the scheduler itself, with the switch on or off (ADR-2431): it queues it on the scheduler's signal
thread after its commit (`agent_hub.scheduler.signals.on_waiting`, `on_workgroup`) and does not wait for it.
Off, the decision of before decides (`agent_hub.operations.placement._beside_parent`, `docs/platform/spec/03-api.md`
section 4.6.2); no new child waits without a device, no read of the
waiting sessions or of their workgroups takes a first child left without a device from a time the switch was on, and
the background job reads at most a batch of them per pass from where its last pass stopped
(`agent_hub.scheduler.reschedule.end_leftovers`, `agent_hub.sessions.child_retry.leftovers`: one statement that reads at
most the batch of index entries), and ends each `stopped` - with the reason `capacity_exhausted` while its request lives
-, never placing it; that request re-runs the scheduler for its workgroup inside itself, as before. The acceptance of
ADR-1774 section 6 on two devices is the condition for switching it on where it is off - #2036 reverted the change
without a switch (#1845) because that acceptance had not run. No route is behind it."""
VM_LAUNCHER = "vm_launcher"
"""The hub's side of the minimal VM launcher of a runner device (ADR-2020 section 4, package ML-03 of
docs/platform/runner-host-inventory.md, contracts/changes/ML-03.md): the three routes of `agent_hub.launcher.routes`
(`GET /v1/device/launcher/orders`, `POST /v1/device/launcher/orders/{id}/result`, `POST /v1/device/launcher/report`)
and the job `launcher.expire`. Off, none of the routes exists and the job reads and writes nothing; the tables stay.
No producer queues an order yet (ML-09 and ML-10 will), and no launcher calls the routes yet (ML-04, ML-08)."""
PLACED_TEST_RUNS = "placed_test_runs"
"""Placed test runs (rule E-92, ADR-1776, the owner's decision A of 2026-12-22): the hub places the test VM of every
`test.run` on the least loaded eligible device. On, `GET /v1/device/state` lists the section `run_placements` to every
device that announced `run.placed` (`agent_hub.runplace.device_state`), `POST /v1/device/work-start` takes the kind
`run`, the routes `POST /v1/device/run-placements/report` and `/cancel` exist and the device socket admits the frames
of a run's stream. Off, nothing of the placement runs and the behaviour is develop's before it: no section, so every
runner keeps its own test runs on its own path; a work start of the kind `run` is `request_invalid` (only a close of a
ticket from before the switch went off is answered); no route (`404`); no stream end admitted; the job
`runplace.switched_off` ends every attempt that still lives and closes every open ticket of kind `run`, which no device
can carry any further (`agent_hub.runplace.jobs`; on, it runs no statement). The physical acceptance
run of ADR-1774 section 6 is the condition for switching it on, first in `dev`; its open violations of ADR-1191 (V1,
V7, V23, V66 of docs/platform/hub-call-inventory.md) are no condition for `stg` or `prd` since the amendment of
2026-12-27 of ADR-1776. In `dev` the switch goes on first, as the means of that run, by the owner's order of
2026-12-26; `stg` and `prd` need the passed run."""
WORK_VM_ANYWHERE = "work_vm_anywhere"
"""A work VM and a browser VM start on any eligible device with room (ML-18 of docs/platform/runner-host-inventory.md,
second part; ADR-1774 V1 and V4, ADR-2020 D-2020-13 and D-2020-14, `agent_hub.workplace.store`): the hub's admission of
work starts (`POST /v1/device/work-start`) places a start of the kind `work` of a caller that announced `work.placed`
on the first eligible device with room by the occupancy order, the caller's own device one candidate among the
others, without moving the session or its task; the target lists it in `work_placements` of its desired state and
reports it (`POST /v1/device/work-placements/report`), the source ends it (`POST /v1/device/work-placements/cancel`).
Off, no new placement is made: every start of the kind `work` is admitted as before (`agent_hub.capacity.starts`),
also for a caller with the feature, and the admission reads nothing more for it. The switch gates only new placements:
a placement made while it was on is settled after it went off - an unstarted one is withdrawn at its ticket's next
poll or close, and the job `workplace.switched_off` ends every running one, whose VM no session can call any more,
every stopped one with its kept disk, and an unstarted one whose source fell silent (`agent_hub.workplace.jobs`; on, it
runs no statement); the reports, the cancel and the target's `work_placements` are served meanwhile - so switching off
never strands a live placement. The session's calls reach a placed VM between two devices, and the runners announce
`work.placed` (contracts/changes/ML-18-ANNOUNCED.md). Its environments are in `src/agent_hub/features.json`, and
switching it is the one line of each environment there."""
GITHUB_HOOK_KINDS = "github_hook_kinds"
"""The kinds `owner` and `app` of a GitHub webhook (ADR-1937 W2, ADR-2032 S2, `agent_hub.webhooks`): on, the webhook
route accepts a delivery signed with an `app` hook for an installation of its App that a public organization of the
platform has bound (`hub.github_app.installation_id`; an unverified choice until ADR-2032 S5, until then such
deliveries are stored and fed, never handed to the pull reader, `relay.APP_HOOK_HANDOFF`) instead of checking one
owner, and an operator may create an `app` hook (`POST /v1/platform/github-hooks` with `kind` `app` and `app_id`). Off,
every hook is checked against its own owner as before and an `app` hook cannot be created; a stored `app` hook stays
stored. No route is behind it."""
GITHUB_WRITE_ECHO = "github_write_echo"
"""The echo of the hub's own writes at GitHub, measured in comparison only (ADR-2032 S1b, `agent_hub.github_echo`): on,
every write the hub sends through the clients of its exits is matched in memory to the webhook delivery the job
`webhooks.relay` hands on after it, and the textfile shows how long each family's echo takes and how often it is late
or missing. Off, nothing is recorded and no line is written. It switches no read off and feeds no decision; no route
and no statement is behind it."""
GITHUB_MIRROR = "github_mirror"
"""The mirror of GitHub's pull request facts, in comparison (ADR-2032 package S3, `agent_hub.ghmirror`): the job
`ghmirror.project` projects the stored GitHub deliveries into the mirror's tables, the job `ghmirror.compare` compares
them with the pull reader's tables and counts each difference by cause, and the textfile shows their figures, as does
`GET /v1/platform/github-mirror` (its field `mirror`). Nothing reads the mirror's facts yet, and no route is behind it.
Off, both jobs read and write nothing, and neither the textfile nor the route names the mirror; the rows written while
it was on stay, and the projector goes on from its position when it is on again."""
GITHUB_MIRROR_CHECKS_MODEL = "github_mirror_checks_model"
"""A head's check runs, statuses and workflow runs in the mirror (ADR-2032 package S4, `agent_hub.ghmirror.checks`):
with `github_mirror` on, the job `ghmirror.project` also projects the stored deliveries `check_run`, `status` and
`workflow_run` into the mirror, bound to the owner whose hook spoke for each (ADR-2032 S3b), which a consumer on the hub
reads for one owner through `agent_hub.ghmirror.ci.head_checks`; no route is behind it. Off, these events are skipped
as before, `head_checks` answers `unknown`, and the rows written while it was on stay; a rebuild of the mirror
(`agent-hub ghmirror rebuild`) projects the deliveries stored while it was off."""
GITHUB_OWNER_MAP = "github_owner_map"
"""The mapping of a GitHub owner to a platform organization (ADR-2032 S3b, `agent_hub.ghmirror.owners`): on, an admin of
an organization asks for an owner (`PUT /v1/orgs/{org}/github-owners/{owner}`), a platform operator confirms it
(`POST /v1/platform/github-owners/{owner}/confirm`) and either ends it (`DELETE /v1/orgs/{org}/github-owners/{owner}`).
Off, the three routes answer `404 not_found`; the rows stay. Nothing reads the mapping yet."""
PR_OUTCOMES_COMPARE = "pr_outcomes_compare"
"""The outcomes of a task's pull requests from the hub's own state, compared first (ADR-1316 P8, first slice,
`agent_hub.tasks.hub_outcomes`): on, the job `contexts.pr_outcomes_compare` derives the outcome of every covered link -
a link a session made for which the watch serves its reader's state, also a closed task's link an open task adopted -
and keeps it beside the booked outcome in `hub.pr_link_outcome_compare`, with the kind of their difference and the
day's count of each new kind. It books, closes and answers nothing. Off, the job reads and writes nothing; the rows
stay. No route is behind it."""
PR_OUTCOMES_BOOK = "pr_outcomes_book"
"""The outcomes of covered links booked from the hub's own state (ADR-1316 P8, second slice,
`agent_hub.tasks.hub_booking`): on, the pass of `contexts.pr_outcomes_compare` runs (also while `pr_outcomes_compare`
is off) and books the hub's outcome of each covered link of an open task whose kind is not `same`, and `POST
/v1/device/pr-outcomes` leaves a link the hub booked alone: the device's item for it is counted per day as agreeing or
differing in `hub.pr_link_outcome_report_day`, never written, until the pass writes that the link left coverage (then
the device's report takes it again, except over a merge the hub booked). The pass books an end once the link's watch
row shows it, or once no device's watch can report it (`agent_hub.tasks.hub_outcomes.unwatched`).
On, the assignment of `GET /v1/device/pr-watch` names each covered link `covered` with GitHub's time of its end
(`agent_hub.contexts.watch._covered`), and a device of ADR-2032 reads nothing of such a link at GitHub. Off, nothing is
booked from the hub's state, no link is named covered and every device report books and every device reads as before;
the bookings kept while it was on stay, and the device's report takes those links again."""
HUB_PULL_FACTS = "hub_pull_facts"
"""The checks around a session's writes read the pull request's facts from the hub instead of GitHub (ADR-2032, pull
request B, `agent_hub.pulls.device_pull`): the query `operation` of `GET /v1/device/core-pulls/{owner}/{name}/{number}`,
which answers the facts of that operation's write. Off, the query is no parameter of the route and every device reads
GitHub as before. No route of its own and nothing recorded behind it."""
ROUNDS_FROM_HUB = "rounds_from_hub"
"""The devices' outcome round takes a covered link from the hub's state (ADR-2032, `agent_hub.contexts.watch`): on, the
`pull` of an assignment item of `GET /v1/device/pr-watch` whose reader's row is current names `ended_at` (GitHub's time
of a merge, else null) and `served_until` (the row's time plus `pulls.device_pull.FRESH_S`), which a device's outcome
round takes until then instead of reading the pull request at GitHub. Off, the assignment's statement and item are
those of before and every device reads as before."""
PULL_RECORDS = "pull_records"
"""Records of a pull request in the Agent database (docs/platform/pull-request-records.md, "Records in addition"): the
extended `review.verdict` stores a review record beside the comment and the page shows the reviews. On, check H3f of
the registration takes `review_record` (`agent_hub.operations.review_records`), check H3g takes `local_ci_record` of a
local CI report's comment (`agent_hub.operations.local_ci_records`), `GET
/v1/orgs/{org}/pulls/{owner}/{name}/{number}` adds `counts` and `head_records`, and the routes of
`agent_hub.records.routes` exist; nothing compares a review comment with a record. Off, the field is ignored, the routes
answer as unknown ones and nothing reads or writes the records."""
PULL_RECORDS_LOCAL_CI = "pull_records_local_ci"
"""The record of kind `local_ci` (docs/platform/pull-request-records.md, "The local CI record"), the switch of its kind:
check H3g stores the local CI record of a report only while `pull_records` and this switch are on
(`agent_hub.operations.local_ci_records.taken`), and the record alone counts - the report's comment is not posted and
its readers read the record (`agent_hub.records.device_local_ci`) - only while `records_decide` is on as well. With
this switch off the local CI report is exactly as before, whatever the other switches say."""
TASK_TODOS = "task_todos"
"""The to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a task"): the table
`hub.task_todo_item`, the count of open to-dos `hub.task` keeps and their storage in `agent_hub.records.store`. Behind
the switch: the operation types `task.todo_list`, `task.todo_add`, `task.todo_done` and `task.todo_drop`
(`agent_hub.records.operations`), the routes of `agent_hub.records.routes`, the sealed kind `task.todo`, and the second
condition of a finished task - an open to-do holds `task.complete` and the hub's own booking
(`agent_hub.tasks.completion`). Off, the types are unknown, the routes do not exist, the kind is refused, and a task
finishes as before; nothing reads or writes the to-dos."""
FINDING_CLASSES = "finding_classes"
"""The three classes of a finding and the harms of a merge blocker (docs/platform/pull-request-records.md, "Three
classes of finding"; ADR-2294): the review prompts of the coordinator's jobs and the record the hub posts
(`agent_hub.coordinator.texts.CLASSES_PROMPT`), the to-dos of a review record for the task responsible for the pull
request (`agent_hub.records.review.store_review`), and the merge condition of the executor's assessment and of the
stored decision (rule `merge_blockers`: the merge blockers of the review records at exactly the assessed head sum to
zero, `agent_hub.mergepolicy.engine.HEAD_BLOCKERS`, and are unknown while that head has no review record, which holds
the merge); `REVIEW.md` states both states. Off, the merge condition, the prompts and the records are as before."""
RECORDS_DECIDE = "records_decide"
"""The record decides (docs/platform/pull-request-records.md, "Order of the work"). One line for the hub, as every
switch; it acts per repository, only on a repository whose Ready, CI and merge the hub decides: a listed coordinated
core repository (`hub.core_repo.coordinated`, an entry of `core_repos.json`), the scope of the hub's flow
(`agent_hub.prflow`) and of the stored decision (`agent_hub.evaluation.decide`). Every other repository keeps its
comments. On, the review facts of such a pull request (the rows of `hub.core_review` and the review columns of
`hub.core_pull`) come from review records only: the reader parses no review comment into them
(`agent_hub.pulls.store.Context.records_decide`), and the transaction that stores a review record writes them
(`agent_hub.records.store.decide_review`) and, for a Review 1 without a merge blocker, records the dispatch of the
head's light checks as an intent of the hub's flow (`agent_hub.prflow.jobs.plan_record` and `record_planned`, called
by `decide_review`, while `hub_pr_orchestration` is on). Every assessment by the kept facts takes Review 1 and Review 2
from the review columns, not from the comments the facts were built from (`agent_hub.automerge.review_columns`): the
flow's passes (`prflow.facts`), the stored decision (`evaluation.decide`, recomputed by the job's next cycle, which
assesses every open pull request of such a repository anyway), the merge executor's assessor (`mergepolicy.engine`)
and auto-merge's decision of a task link (`automerge.store` through `hubfacts.facts_of`); only a review of exactly the
head counts, and only while a review record of that head carries it (a comment without a record counts for nothing,
rows of comments parsed before stay as history), and no Review 2 is waived for a merge (ADR-1153). The claim of the
one review comment of a head (ADR-1145) is not written for a pull request of such a repository: the uniqueness of the
review record takes its place (`agent_hub.operations.reviews.claim`). The workflow that listens for the comment stays.
Never turn it on before the registration of review records (the operation that stores them and calls `decide_review`)
is merged: until then no record is written, while the reader already stops parsing review comments and the claim
stops, so no review would count. Off, every path is as before: the comments decide."""
PULL_RECORDS_CLOSING = "pull_records_closing"
"""The start of the kind `closing` (docs/platform/pull-request-records.md, "Closing and notice records";
`agent_hub.records.hub_records`): with `pull_records` on as well, the coordinator's step that closes a finished head
stores the hub's closing record, and with `records_decide` on too nobody posts the closing comment: a closing job names
`agent_hub.coordinator.texts.RECORDED_CLOSING`, and while the hub leads the head is closed without that job unless its
Ready is left to the session (ADR-3371 point 7). Off, no closing record is stored and the closing comment is as before,
whatever the other switches say."""
PULL_RECORDS_NOTICE = "pull_records_notice"
"""The start of the kind `notice` (docs/platform/pull-request-records.md, "Closing and notice records";
`agent_hub.records.hub_records`): with `pull_records` on as well, the guard of open pull requests stores a notice
record with each order and person-wait count, and check H3h takes a session's `notice_record`
(`agent_hub.operations.notice_records`); with `records_decide` on too the guard's notice asks for the parameter `notice`
instead of a comment (`agent_hub.notices.pull`). Off, no notice record is stored, H3h ignores the field, and every
notice is as before, whatever the other switches say."""
PULL_RECORDS_RELEASE = "pull_records_release"
"""The release record of a pull request (docs/platform/pull-request-records.md, "How a release is recorded"), the switch
of its kind beside `pull_records`: while both are on, check H3f (release) of the registration of a `github.comment`
takes `release_record` (`agent_hub.operations.release_records`) and the device state names `limits.release_record`
true; while `records_decide` is on as well, the record alone counts and the comment is not posted. Either off, the field
is ignored and the comment is posted exactly as before."""
PULL_RECORDS_VISUAL_REVIEW = "pull_records_visual_review"
"""The kind of record `visual_review` (docs/platform/pull-request-records.md, "The visual review as a record"), the
visual review of screenshot baselines of ADR-1525: while it and `pull_records` are on, check H3f stores the record
of a `review.verdict` with `visual_record` (`agent_hub.operations.review_records`); while it and `records_decide` are
on, the record alone counts - the answer says `decides`, a visual review comment of a listed coordinated core
repository is refused (`visual_recorded`), and the facts build adds the carry of the records (`visual_carry.on`). With
it off, or with the other switch off, that part is exactly as before: the facts are ignored, the comment is posted and
the carry reads the comments."""
PULL_RECORDS_ALL_REPOSITORIES = "pull_records_all_repositories"
"""The records of the pull requests outside the core repositories (docs/platform/pull-request-records.md, "Order of the
work", last step; `agent_hub.records.outside`). It acts only while `pull_records` is on as well. On, the hub names
`all_repositories` in `GET /v1/device/core-repos`, so a device names a pull request it creates, pushes to or rebases
with its head in the clear also outside the core repositories, and the hub keeps it as a row of `hub.pull_record_pull`
(`POST /v1/device/pr-involvement`); check H3f of a `review.verdict` stores the review record of such a pull request
against that row (`agent_hub.operations.review_records`), without a comparison with a comment; the record routes and
`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos` serve such a pull request. A repository the hub lists only for
the overview (`hub.core_repo.coordinated` false) keeps its review comments (`not_core`). Off, a pull request outside the
core repositories behaves exactly as before: its review stays a comment, the device names nothing more and the routes
answer `404` for it."""
PULL_RECORDS_OUTSIDE_HUB = "pull_records_outside_hub"
"""The hub acts itself for the pull requests outside the core repositories (docs/platform/pull-request-records.md, "The
hub acts outside the core repositories"; `agent_hub.records.outside_read`, `agent_hub.records.outside_write`). It acts
only while `pull_records` and `pull_records_all_repositories` are on as well. On, the reader `pulls.read` reads the open
rows of `hub.pull_record_pull` in the repositories the hub's existing installation reaches, check H3e decides a Ready of
such a pull request from that read and its review records instead of `not_coordinated`, the job `records.outside_write`
marks an accepted one ready and a finished draft without any request (`agent_hub.records.outside_own`), a clean
Review 1 record of such a pull request marks the start of its light checks, which the job `records.outside_light`
dispatches (`agent_hub.records.outside_light`), and the hub's start registers the
Ready-only writer of the installation's organization (`agent_hub.prflow.ready_writer`; while `hub_pr_live` is on the
full one, which writes Ready alike), which also lets the hub write Ready in the core repositories. While
`merge_executor` is on as well, the reader builds the facts of auto-merge of such a pull request and the job
`records.outside_merge` asks the one merge executor for its merge on the rule and the conditions of a core pull request
(`agent_hub.records.outside_merge`). Off, all of that is exactly as before: nothing reads GitHub for such a pull
request, H3e answers `not_coordinated`, no record marks a start, no writer is registered and nothing is merged."""
ORG_KAS = "org_kas"
"""The KAS login of the mail provider belongs to the organization (the owner decision of 2026-12-23, ADR-418 and
ADR-1892 as amended, `agent_hub.credentials.orgkas`): every active admin of an organization stores, replaces, reads,
reveals (each reveal audited without the value) and removes the organization's one `kas` record and moves its own `kas`
record from before to the organization (the routes `/v1/orgs/{org}/kas`, `/kas/reveal` and `/kas/move`); a user's
`PUT /v1/me/credentials/kas` is `403 forbidden` with reason `org_owned`, while the user's stored record stays readable,
deletable and rotated with the user's `CK`. The organization's KAS login is on exactly while both this switch and
`org_subscriptions`, whose wraps give the admins the organization's key, are on (`routes.org_kas_on`; the agent tool
and the web client read both alike): with either off everything is as with this switch off - the routes answer
`404 not_found` and a user stores a `kas` record as before. Off, nothing new is stored, moved or shown: the
routes do not exist and a user stores a `kas` record as before; a record of an organization stored while it was on
stays stored, is listed in `program_records` and sealed again by every rotation of the organization's key, is kept from
sessions (the list leaves it out for an agent paired to a session, and such an agent's rotation stays refused while it
is held), refuses a company write of a new epoch while its author left (`org_rotate_first`, `records._new_org_epoch`),
and no device reads it. A person switches it on for an environment in `features.json` only once every admin's agent
tool and the web client carry this change (ADR-418 as amended) - a tool from before knows only the rule of the current
readers, so its rotation of the organization's key is blocked once the admin who stored the record has left."""
WORK_THROUGH = "work_through"
"""Sessions work their task through to the end (the owner's order of 2026-12-23, ADR-2194): on, the device state names
the question rule `question_rule` (`agent_hub.sessions.question_rule`), which only runners and guests before #3282
read. That no session turns to a person (`human.question`, `human.approval`, `person.request`, `AskUserQuestion`;
ADR-2911) holds whatever the switch. The
continuation of an early stop of a main session (`agent_hub.earlystop`) is behind it as well: the route
`GET /v1/device/early-stop-rule` (`feature=WORK_THROUGH`), the device-state field `early_stop_rule_version`, the job
`earlystop.decide` and the notice kind `early_stop` (`agent_hub.notices.early_stop`). Off, the device state names
`question_rule` null and leaves out `early_stop_rule_version`, the route does not exist (`404`), the job reads and
writes nothing and no notice of the kind is listed: every turn end is left as before."""
CI_START_ACTION = "ci_start_action"
"""The start of the light checks of a pull request head as a platform action (docs/platform/pull-request-records.md,
"The comments end"; `agent_hub.cistart`; no heavy check runs in the CI, ADR-4552): on, a member with write rights asks
the hub with `POST /v1/workgroups/{wg}/ci-starts` (the web's control on the pull request page, `agent-platform pr
ci-start` of a local agent and of the hosted orchestrator), and the CI controller takes each start once through
`GET /v1/device/ci-starts` and `POST /v1/device/ci-starts/{start}`. Off, the routes do not exist (`404`), the CLI
refuses with `ci_start_action_off`, the web shows no control, and the comment `/agent-ci run <head sha> <check> ...`
is the only way, as before. On, the CI controller ends the comment command: the device's read of the starts tells it
that the hub offers them (`action`), and a new command is handled and starts nothing (`Controller.comments_end`)."""
GUEST_HUB_LINK = "guest_hub_link"
"""The guest of a work VM speaks to the hub itself (ML-06 of docs/platform/runner-host-inventory.md, first part;
ADR-2020 D-2020-7 and D-2020-9, contracts/changes/ML-06.md, `agent_hub.guestlink`): the routes
`POST /v1/device/guest-links` (a device asks for a link of a work VM it started and gets a single-use enrollment code,
valid for minutes), `GET /v1/device/guest-links` (the state of the device's recent links),
`POST /v1/device/guest-links/end` (the device deleted the VM: its links end), `POST /v1/guest/enroll` (the VM signs in
once with the code and its own new key) and `POST /v1/guest/health` (the VM's signed health report).
A device that reads a link `live` takes it as the VM's answer instead of asking the VM through `limactl shell`, between
its own asks as far apart as the hub's `own_ask_max_s` of the same answer allows. The device state names `guest_links`
true to a platform device while the switch is on
(`agent_hub.guestlink.device_state`), and a runner calls the routes only then. Off, none of the routes exists and the
section is absent: a device calls none of them and asks every work VM itself as before; the table stays."""
HUB_SELF_MERGE = "hub_self_merge"
"""The hub merges every finished pull request of an admin by itself (KONZEPT E-60, supplements of 2026-12-24 and
2026-12-26; docs/pull-request-lifecycle.md, "The hub merges by itself"; `agent_hub.automerge.selfmerge`): on, a pull
request into an allowed base needs no class of ADR-1276 any more - the class stays recorded information -, and the hub
takes a finished draft out of draft by itself. Every other condition holds as before, and nothing here merges into
`staging` or `main`. It acts only where the hub hands merges to its executor (`agent_hub.merging.policy.hands_over`).
Off, every decision is as before. No route is behind it."""
CENTRAL_IMAGES = "central_images"
"""The images of the VMs are built once by the hub's order and fetched by their digest (ADR-2020 D-2020-8, package ML-05
of docs/platform/runner-host-inventory.md, contracts/changes/ML-05.md, `agent_hub.images`): an operator orders the
build of an image of a commit (`POST /v1/platform/image-builds`), the job `images.loop` places its build VM on an
eligible runner device and names the central executor that keeps the image, the device and the executor read their
part (`GET /v1/device/images`) and report it (`POST /v1/device/image-builds/{id}/report`), and a stored image becomes
the current one of its kind, fetched by its address and SHA-256; the job retires all but the two newest of a kind and
queues the launcher's delete of a retired image a device still holds, and the scheduler's occupancy counts every live
build on its device (`agent_hub.scheduler.occupancy.IMAGE_BUILDS`). Off, none of the four routes exists, the job reads
and writes nothing and the occupancy runs no statement of it; every device builds its images as before, and the rows
stay stored. Switched on again, the job's loss check reaches every live build in turn and ends or places again what
went stale. All twelve request paths that count the occupancy have their own timing scenes with it off and on, which
`tests/platform/hub/images/occupancy_switch.py` lists with the jobs that count it and are no calls; the scenes are
marked `timing` and run in the heavy test runs of their directories (`tests/platform/heavy-suites.json`), whose last
results docs/platform/test-results.csv holds; figures of some of them stand in docs/platform/hub-call-inventory."""
CENTRAL_BUILDS = "central_builds"
"""The hub orders the image builds of the signed build rules, branch rules and external rules alike (ADR-538 section
4c, docs/platform/runbooks/central-executor.md sections 9 to 10, `agent_hub.centralbuilds`): on, the job
`centralbuilds.loop` reads the heads of the rules in force and decides every build, the desired state orders the steps
of a central executor (`central.builds`) and the builds of a runner device (`central_builds`), and both report through
`POST /v1/device/central-builds/steps` and `POST /v1/device/central-builds/reports`. It is the one control of the
builds: a runner has no setting for them, a central executor announces `central.builds` once its archive channel is
set up. Off, the hub orders no new build: the job reads no branch head, makes no build for one and starts no waiting
build, which stays `waiting`. A build that runs already (`agent_hub.centralbuilds.loop.RUNNING`, from `judge` to
`publish`) is finished as while the switch is on - its losses, retries and placement, its orders in both desired-state
lists, its reports, its publication and its place in the occupancy -, as a newer head never cancels a running build
either; so nothing but the ordering depends on the switch, and no route is behind it. With nothing running the job only
asks whether a build runs. Whatever the switch says, the build rules are signed, stored, listed
(`GET /v1/platform/build-rules`, with the published images) and handed to the executor (`central.build_rules`), so they
can be prepared while it is off. Switched on again, the next pass judges the current heads and starts the waiting
builds; one of a rule removed meanwhile ends `superseded`, also while no rule is in force any more."""
FEATURES = (
    WORK_MANAGEMENT,
    DEVICE_RETIREMENT,
    REPO_OVERVIEW,
    WORKSPACE_USAGE,
    COST_MONITORING,
    AI_VALUE,
    MULTI_AGENT,
    TASK_HANDLING,
    DIRECT_MESSAGES,
    MILESTONES,
    MAC_BOOKING,
    REFERRAL,
    START_NET_FREE,
    TASK_GLANCE,
    VM_CLASSES,
    DEVICE_CAPACITY_CHARTS,
    PULLS_STALE_BY_PERSON,
    AUTO_FIX_CONFLICTS,
    COORDINATOR_BASE_MERGE,
    START_DEVICE_CAPACITY,
    URGENCY_QUOTA_PAUSE,
    COORDINATOR_REVIEW_CARRY,
    COORDINATOR_REVIEW1_SCOPE,
    COORDINATOR_CHECK_TRIAGE,
    COORDINATOR_LIGHT_ON_PUSH,
    OPEN_PULL_GUARD,
    PULL_PAGE_LINK,
    PULL_SUPERVISION,
    TESTS_IN_RUN_VM,
    WORK_VM_ONE_CORE,
    WORK_VM_ONE_CORE_ALL,
    MERGE_REQUESTS,
    MERGE_EXECUTOR,
    HUB_PR_ORCHESTRATION,
    HUB_PR_MERGE_HANDOFF,
    HUB_PR_LIVE,
    MERGE_CRITERIA_HUB,
    STEP_CONFIRMATION,
    RUN_VM_LIFETIME,
    TEST_RUN_FILES,
    WARM_VM_POOL,
    ORG_SUBSCRIPTIONS,
    FLEET_DEVICE_HARDWARE,
    HEAD_READ_INSTALLATION,
    ADMIN_PRIVATE_ACCESSES,
    PULLS_ONE_PAGE,
    E93_AGENT_DB_AUTHORITY,
    PULL_DECISION_READ,
    PULLS_AGE_FILTER,
    GITHUB_DELIVERY_LEDGER,
    PLACEMENT_FREE_FIGURE,
    CHILD_ANYWHERE,
    VM_LAUNCHER,
    PLACED_TEST_RUNS,
    CI_CHECK_ANYWHERE,
    WORK_VM_ANYWHERE,
    GITHUB_HOOK_KINDS,
    GITHUB_WRITE_ECHO,
    GITHUB_DELIVERY_REDELIVERY,
    GITHUB_MIRROR,
    PR_OUTCOMES_COMPARE,
    HUB_PULL_FACTS,
    ROUNDS_FROM_HUB,
    PULL_RECORDS,
    PULL_RECORDS_LOCAL_CI,
    TASK_TODOS,
    FINDING_CLASSES,
    RECORDS_DECIDE,
    PULL_RECORDS_CLOSING,
    PULL_RECORDS_NOTICE,
    PULL_RECORDS_RELEASE,
    PULL_RECORDS_VISUAL_REVIEW,
    PULL_RECORDS_ALL_REPOSITORIES,
    PULL_RECORDS_OUTSIDE_HUB,
    WORK_THROUGH,
    GITHUB_MIRROR_CHECKS_MODEL,
    CI_START_ACTION,
    GITHUB_OWNER_MAP,
    GUEST_HUB_LINK,
    HUB_SELF_MERGE,
    PR_OUTCOMES_BOOK,
    CENTRAL_IMAGES,
    CENTRAL_BUILDS,
    ORG_KAS,
    ORG_PROGRAM_SUBSCRIPTIONS,
)
"""The features the hub knows: the file names exactly these, and a route or a field names one of them."""
KIND_FEATURES: Mapping[str, str] = MappingProxyType(
    {
        "filter.profile": WORK_MANAGEMENT,
        "workflow.profile": WORK_MANAGEMENT,
        "resolution.profile": WORK_MANAGEMENT,
        "type.profile": WORK_MANAGEMENT,
        "topic.key": WORK_MANAGEMENT,
        "board.profile": WORK_MANAGEMENT,
        "milestone.profile": MILESTONES,
        "milestone.item": MILESTONES,
        "task.todo": TASK_TODOS,
        "task.worklog": WORK_MANAGEMENT,
        "sprint.profile": WORK_MANAGEMENT,
        "pr.fix_instruction": AUTO_FIX_CONFLICTS,
        "rule.profile": WORK_MANAGEMENT,
    }
)
"""The sealed event kinds that belong to a feature (ADR-906 section 12, invariant 10): while the feature is off in
the hub's environment the hub takes no new event of the kind and no read names it (`Switches.off_kinds`,
`agent_hub.events.store.configure`); the events it stored while the feature was on stay stored and valid. The package
whose scope names a sealed event kind adds its row here."""
TOP_KEYS = frozenset({"schema", "features"})
FEATURE_KEYS = frozenset({"environments"})


class FeaturesInvalid(ValueError):
    """The feature file is missing, no JSON or not in the form of `SCHEMA`; the hub does not start."""


@dataclass(frozen=True)
class Switches:
    """The switches of one hub process: its environment and the features that are on there."""

    environment: str
    on: frozenset[str] = frozenset()

    def enabled(self, feature: str) -> bool:
        """Whether `feature` is on in this hub's environment (an unknown name is off)."""
        return feature in self.on

    def off_kinds(self) -> frozenset[str]:
        """The event kinds of `KIND_FEATURES` whose feature is off in this hub's environment."""
        return frozenset(kind for kind, feature in KIND_FEATURES.items() if feature not in self.on)

    def published(self) -> dict[str, bool]:
        """`features` of `GET /v1/config`: every known feature with its switch."""
        return {name: name in self.on for name in FEATURES}


OFF = Switches(LOCAL)
"""Every feature off: the value of a configuration that was built without the feature file."""


@dataclass(frozen=True)
class Features:
    """The parsed file: per feature the switch of every environment."""

    switches: Mapping[str, Mapping[str, bool]]

    def of(self, environment: str) -> Switches:
        """The switches of a hub in `environment` (one of `ENVIRONMENTS`)."""
        if environment not in ENVIRONMENTS:
            raise FeaturesInvalid(f"{environment!r} is no environment")
        return Switches(environment, frozenset(name for name, found in self.switches.items() if found[environment]))


def _object(value: Any, keys: frozenset[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise FeaturesInvalid(f"{where} must be an object")
    unknown = set(value) - keys
    if unknown:
        raise FeaturesInvalid(f"{where} has unknown keys: {', '.join(sorted(unknown))}")
    missing = keys - set(value)
    if missing:
        raise FeaturesInvalid(f"{where} misses keys: {', '.join(sorted(missing))}")
    return value


def parse(data: Any) -> Features:
    """The feature file of `data` (the loaded JSON); `FeaturesInvalid` for anything out of form."""
    entry = _object(data, TOP_KEYS, "features file")
    if entry["schema"] != SCHEMA:
        raise FeaturesInvalid(f"schema must be {SCHEMA}")
    features = _object(entry["features"], frozenset(FEATURES), "features")
    found: dict[str, Mapping[str, bool]] = {}
    for name in FEATURES:
        feature = _object(features[name], FEATURE_KEYS, f"features.{name}")
        switches = _object(feature["environments"], frozenset(ENVIRONMENTS), f"features.{name}.environments")
        for environment in ENVIRONMENTS:
            if not isinstance(switches[environment], bool):
                raise FeaturesInvalid(f"features.{name}.environments.{environment} must be true or false")
        found[name] = {environment: switches[environment] for environment in ENVIRONMENTS}
    return Features(found)


def load(path: Path = PATH) -> Features:
    """The feature file (`PATH`); `FeaturesInvalid` when it is missing, no JSON or out of form."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise FeaturesInvalid(f"features file unreadable: {type(error).__name__}") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise FeaturesInvalid("features file is no JSON") from None
    return parse(data)


def environment_of(hub_url: str | None) -> str:
    """The environment of a hub by its public URL (module docstring): `dev`, `stg`, `prd`, else `local`."""
    host = (urlsplit(hub_url or "").hostname or "").lower()
    if "." not in host or host.replace(".", "").isdigit():
        return LOCAL
    label = host.split(".", 1)[0]
    if label.startswith("dev-"):
        return "dev"
    if label.startswith("stg-"):
        return "stg"
    return "prd"


def switches(hub_url: str, path: Path = PATH) -> Switches:
    """The switches of the hub with the public URL `hub_url`, from the feature file."""
    return load(path).of(environment_of(hub_url))
