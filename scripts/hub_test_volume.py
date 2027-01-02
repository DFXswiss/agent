"""The volume data set of the web suite's volume gate (KOR-35, ADR-086 section 4), seeded by the device double.

`scripts/hub_test_director.py` serves these routes (only loopback, only for tests):

- `POST /volume/seed {counts?}`: starts seeding in a background thread (once per hub; a repeat answers the running or
  finished seed); `GET /volume/seed` answers `{"state": "running" | "done" | "failed", "data"?, "error"?}`.
- `POST /volume/invite {}`: a new admin invitation of the volume org (`{"code"}`), joined by a browser user of a
  volume project with the suite's `joinWithCode` (its own passkey and identity).
- `POST /volume/joined {"user_id"}`: what the joined user needs to see at volume: the notifications (rows of the
  notifications area, content-free), the founder's direct messages to the user (`direct_messages`: one conversation of
  `COUNTS["direct_messages"]` long messages, sealed to the user's key, ADR-1050), the platform role `inviter` (the
  platform invitations screen and the platform overview) and, once per hub, the fleet of the platform overview
  (`fleet`: further devices, VMs of every group, foreign organizations).
- `POST /volume/subscriptions {"user_id"}`: what the Claude subscriptions of the joined user need at volume, after the
  user's own client wrote the records (`web/e2e/volume/fixtures.ts`; a record is sealed under its owner's credential
  key, which this process never holds): their readings, the usage per person and session, and the subscriptions of
  another owner (the founder) shared with the volume org (`subscriptions`), and the limits of the user's first own
  subscription with the observations that made them (`limits`, SUB-LIMITS).
- `POST /volume/measured {"owner_id"}`: the outcome of the measurement for every further subscription of an owner (an
  organization, whose records its admin's client wrote) without a reading; the hub lists none before (`measured`).
- `POST /volume/live {"seconds", "rate"}`: live load for `seconds` - session events of the live sessions (in other
  tasks of the big workgroup), about `rate` per second in total, stored and announced like the outbox does.

The data set is built the way the clients build it - nothing bypasses the encryption of user-authored content:

- a founder (a user principal with a registered identity, held only by this process) creates a non-private org through
  the orgs area (`create_org`), the operator grants it platform access (platform log), and a platform device of this
  process (certified, offline, never a scheduling candidate) is assigned to the big workgroup with its wrapped key;
- members and org devices are real principals with their own keys: one `invite` batch of the founder, then one
  `accept` batch per member (`member.profile` included) and per device, through `append_batch` with every log rule;
  open invitations and the platform invitations stay open (at the list caps);
- every event (`task.meta`, `prompt`, whiteboard, the session kinds, operation parameters and results) is
  sealed with the scope key and signed by its author and stored through `append_events` with every hub check, in
  big transactions; rows without content (tasks, sessions, operations, notifications) are inserted directly, like
  `scripts/hub_test_events.py` does for subagent sessions;
- the pull-request links are made by the founder through the hub's `link_by_user` (the route's store step) with the
  body sealed under the workgroup key and the tag of 04-crypto.md section 4.11a, like a browser links an address;
  what the hub read of each pull request is a row without content, inserted directly;
- the fleet (after the join, never cached: presence and samples are of the running hub): the further platform devices
  enroll and are certified like every device of the double (`create_device`); the foreign organizations are created
  through `create_org` by founders of their own, a private one with a platform invitation bound to its founder as a
  registration binds it; VMs and metric samples are rows without content, as the outbox stores them, and the samples
  of the online devices are written again every few seconds, as a runner samples; the central work starts that wait
  for the devices are rows of the hub's queue without content, as the hub stores a runner's ticket;
- the subscriptions of the founder are records sealed under a credential key of its own (first epoch through the
  hub's `rotate`, records through `put_identity`, the use mirror through `set_use`); readings go through the hub's
  `store_reading`, usage through the statement of the hub's outbox handler (`agent_hub.subscriptions.outbox.UPSERT`).

Sizes (`COUNTS`, overridable per request) and why: `docs/platform/decisions/KOR-35.md`.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import Any, Protocol, cast
from uuid import UUID

import psycopg
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_guest import contentfree
from agent_hub import vm_size
from agent_hub.agents.store import acting_user
from agent_hub.audit import chain as audit_chain
from agent_hub.automerge import mergerules
from agent_hub.capacity import starts
from agent_hub.community import crypto as community_format
from agent_hub.community import distribution as community_keys
from agent_hub.community import store as community_store
from agent_hub.contexts import store as context_store
from agent_hub.credentials import records as credential_records
from agent_hub.credentials.given import Given
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto import context as context_format
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto import directmessage as dm_format
from agent_hub.crypto import event as event_format
from agent_hub.crypto import invite as invite_format
from agent_hub.crypto import subaddress as address_format
from agent_hub.crypto import wrap as wrap_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, body_json, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity, ed25519_public_raw, x25519_private_raw, x25519_public_raw
from agent_hub.deploy import entries as deploy_entries
from agent_hub.deploy import mailbox as deploy_mailbox
from agent_hub.deploy import record as deploy_record
from agent_hub.deploy import sshsig as deploy_sshsig
from agent_hub.deploy import targets as deploy_targets
from agent_hub.device import runner_version
from agent_hub.directmessages import store as dm_store
from agent_hub.errors import HubError
from agent_hub.events.notify import announce
from agent_hub.events.store import StoredEvent, append_events
from agent_hub.glance.check import flows as core_flows
from agent_hub.http.context import HubContext
from agent_hub.log.entries import entry_hash, sign_log_entry
from agent_hub.measuring import nights
from agent_hub.merging import requests as merge_requests
from agent_hub.orgs.append import Appender, AppendResult, append_batch
from agent_hub.orgs.genesis import create_org
from agent_hub.pulls import derive, lists, overview, skips
from agent_hub.release import text as release_text
from agent_hub.sessions import taskstate
from agent_hub.stream.publish import Audience, publish
from agent_hub.subscriptions import store as subscription_store
from agent_hub.subscriptions.outbox import UPSERT as USAGE_UPSERT
from agent_hub.subscriptions.outbox import slot_of
from agent_hub.wraps.rules import cred_epoch

Json = dict[str, Any]
Pool = ConnectionPool[psycopg.Connection[Any]]
Connection = psycopg.Connection[Any]
STALE_PERSONS = 14
"""The members the old pull-request links are set to by hand (`pr_links`): more than the ten of a landing page."""
OLD_LINKS_BACK = timedelta(days=3)
"""How far back the older half of the pull-request links starts (`pr_links`): clearly older than 24 hours, also after
the cache's `MAX_AGE` of 12 hours (`scripts/hub_test_volume_cache.py`) and a run of hours on top."""
YOUNG_LINKS_BACK = timedelta(hours=2)
"""How far back the younger half starts: past the 15 minutes of ADR-608's bound as before, and inside 24 hours with
more than eight hours to spare after the cache's `MAX_AGE` of 12 hours, so it never turns old during a volume run."""
Held = tuple[str | None, str | None]
"""What the hub holds of a named pull request (`hub.pr_link_pull`): its `state` and the `read_error` of its read."""
LINKS_OPEN: tuple[Held | None, ...] = (("open", None),)
LINKS_UNKNOWN: tuple[Held | None, ...] = (None, (None, None), (None, "not_installed"), (None, "failed"))
"""What makes a link's state unknown, by the reasons `not_tied` (nobody named its pull request to the hub),
`not_read_yet`, `not_core` and `read_failed`."""
LINKS_ENDED: tuple[Held | None, ...] = (("merged", None), ("closed", None))

COUNTS: dict[str, int] = {
    "chat_per_kind": 10_000,
    "small_per_kind": 1_000,
    "tasks": 5_000,
    "notifications": 2_000,
    "members": 200,
    "org_devices": 150,
    "org_invites": 200,
    "platform_invites": 1_000,
    "whiteboard_entries": 300,
    "whiteboard_versions": 200,
    "subagent_depth": 6,
    "subagent_siblings": 30,
    "live_sessions": 20,
    "community_messages": 2_000,
    "community_mutes": 120,
    "pr_links": 1_000,
    "pr_links_unknown": 160,
    "pr_links_ended": 40,
    "task_links": 1_000,
    "task_changes": 180,
    "log_queries": 500,
    "shared_subscriptions": 400,
    "subscriptions": 64,
    "subscription_sessions": 300,
    "subscription_people": 5,
    "founder_subscriptions": 12,
    "subscription_limits": 300,
    "fleet_devices": 4,
    "fleet_vms": 235,
    "fleet_orgs": 6,
    "fleet_device_orgs": 12,
    "vault_items": 24,
    "direct_messages": 40,
    "monitors": 120,
    "value_tasks": 1_200,
    "value_hours": 3,
    "value_people": 30,
    "value_subscriptions": 12,
    "value_served": 4,
    "value_usage_days": 92,
    "value_usage_sessions": 40,
    "value_usage_foreign": 8,
    "core_pulls": 120,
    "core_list_rows": 700,
    "red_branch_pulls": 120,
    "measuring_runs": 120,
    "ci_starts": 120,
    "pull_notes": 120,
    "merges": 120,
    "merge_transitions": 120,
    "pull_overview": 50,
    "merge_rules": 100,
    "children": 500,
    "deploy_signatures": 20,
    "deploy_retired": 60,
    "release_entries": 60,
    "release_devices": 22,
    "approval_keys": 20,
    "watchers": 200,
    "worklogs": 250,
    "todos": 120,
    "topics": 60,
    "timeline_epics": 150,
    "timeline_links": 100,
    "issue_types": 100,
    "resolutions": 100,
    "rules": 2_000,
    "rules_live": 200,
    "rule_runs": 500,
    "browser_actions": 120,
    "credits": 120,
    "founder_passkeys": 12,
    "ended_agents": 12,
    "push_devices": 3,
}
"""The data set of ADR-086 section 4 (operations: one card per chat round, so `chat_per_kind` of them). Members, org
devices and open org invitations stay below the ADR's 500/600/1 000 while the first sign-in of a browser into an org
with about 3 300 membership-log entries does not finish within 5 minutes (decisions/KOR-35.md section 7). The
subscriptions and the fleet are the sizes of the calm pages (ADR-796; decisions/KOR-35.md section 20).
`fleet_device_orgs`: the foreign organizations the volume device serves beside its own, more than the ten the page of a
device names.
`subscription_limits`: the limits of the joined user's first own subscription (SUB-LIMITS), several pages of its page
"Refusals and limits". `vault_items`: the items of the joined user's personal vault collection (ADR-904 S1e), more
than the landing page and the first window of its full list show; they are sealed under the user's credential key,
which this process never holds, so the user's own side writes them (`web/e2e/volume/fixtures.ts` `ownVaultItems`) -
the seed only names the count.
`direct_messages`: the long messages of the founder to a joined user (ADR-1050), one conversation of more than ten
messages, written when the user has joined (`joined`), since they are sealed to the user's key.
`value_*`: the token consumption of the AI value overview (ADR-1164, `Seeder.value`) - more tasks with tokens than its
full list holds (`agent_hub.costs.read.TASKS_MAX`), each with `value_hours` token hours in the last 30 days, more
responsible people than its overview shows, and `value_subscriptions` of the shared subscriptions with a tier.
`value_served`, `value_usage_*`: the usage rows of `hub.subscription_usage` the overview and its settings write find the
subscriptions that served the organization in (about 1.27 million rows, as in production): a member's primary record and
`value_served` other records without a use mirror (counted only because they served; the first one is a member's
primary record of the second program) carry `value_usage_sessions` sessions of the volume org in every five-minute slot
of the last `value_usage_days` days and `value_usage_foreign` sessions of another organization; the shared
subscriptions get none, so "Who used how much" keeps its data.
`pr_links`, `pr_links_unknown`, `pr_links_ended`: the linked pull requests of the volume workgroup by the state the hub
stores (`Seeder.pr_links`, contracts/changes/PULLS-LINK-STATES.md): the open ones of its lists and figures, the ones of
unknown state, more than one page of 100 and a quarter for each reason, and the ended ones, in no list of the workgroup.
`core_pulls`: the core pull requests of the big task (TASK-GLANCE), more than the hub's cap of 100 of the task at a
glance, so its head shows ten and its full list `/o/:org/t/:task/pulls` a hundred.
`pull_notes`: the notes of tasks about the first pull request of `core_pulls` (ADR-2925), so its card shows five and its
list page `/github/:owner/:repo/pull/:number/notes/:org` all, in more than one page.
`core_list_rows`: the rows of each of the two lists (ADR-2784) of the core repository of `core_pulls`, about those of
its test runs on `develop`, so every list behind the page `/github/DFXswiss` has more than one page of 100.
`red_branch_pulls`: the pull requests in question of the one cause that turned `main` of the core repository of
`core_pulls` red (ADR-4679), so the card of its branches shows ten of them and its list page
`/o/:org/repos/:owner/:name/branches` all.
`measuring_runs`: the measuring runs of the core repository of `core_pulls` (ADR-2852), one a night, so the page
`/o/:org/repos/measuring/runs/all` has a dozen pages of the hub, and as many nights without one before them for
`/o/:org/repos/measuring/nights/all` and as many rows that need a person for `/o/:org/repos/measuring/given/all`.
`pull_overview`: the repositories of the org's setting of the open pull request overview (ADR-1516), the most it may
hold (`agent_hub.pulls.overview.MAX_REPOS`), so its landing page shows ten rows with "Show all" and its sub-page
`/o/:org/pulls/repos` all of them; the first is the core repository of `core_pulls`, read and kept current
(`Seeder.read_core`), so its page `/o/:org/pulls/repos/DFXswiss/agent` lists its open pull requests in two pages.
`merge_rules`: the org's rules of when the hub merges, per repository and base (ADR-1153, amendment of 2026-12-26), the
most it may hold (`agent_hub.automerge.mergerules.RULES_MAX`), so `/o/:org/settings/merge-rules` shows ten of them and
`/o/:org/settings/merge-rules/all` every one.
`children`: the children of the big task, made an epic (work management, WM-08): the hub's bound of children per parent,
so the tab "Details" shows ten of them and the full list `/o/:org/t/:task/children` all, in more than one page.
`deploy_signatures`: the signature entries of the one open request of the volume deploy target (ADR-849 section 7), each
verified by the approval page, below the hub's 30 signatures per person and hour.
`deploy_retired`: the retired deploy targets of the volume workgroup, older than the one with the open request, more
than one page of their list `/o/:org/w/:wg/settings/deploy-targets` (50).
`release_entries`: the checks of the open release pull request `staging` -> `main` of `core_pulls`, and as many pull
requests and migrations it brings, all in the one list of `/github/:owner/:repo/pull/:number/release/:org/:wg`.
`release_devices`: the devices of the rollout of that release (`Seeder.rollout`), each updated and reopened in a step
of its own beside the five steps of the whole, so `/github/:owner/:repo/pull/:number/release-steps/:org/:wg` lists 49;
the device's status text holds at most 16 KiB.
`merge_transitions`: the transitions of the one ended merge of the first pull request of `core_pulls` in the audit, more
than two pages of 50 of `/github/:owner/:repo/pull/:number/merge-history/:org/:wg`.
`approval_keys`: the active approval passkeys of the joined user (ADR-849 section 5), the hub's `PER_USER`, so the
approval page shows two of them (`KEYS_SHOWN`), then the link "Show all {n}" to its sub-page `.../keys` with all of
them; public keys only, written when the user has joined (`joined`).
`watchers`: the open watches of the big task (work management, WM-17), the hub's bound per task, by the founder and the
members (as many as there are), so the detail column shows five and `/o/:org/t/:task/watchers` all.
`worklogs`: the work logs of the big task (WM-17), every tenth voided, more than one page of the hub's list (200), so
the detail column shows the newest five and `/o/:org/t/:task/worklogs` all, in more than one page.
`todos`: the to-dos of the small task (pull request records, behind the switch `task_todos`), a person's each, every
seventh dropped, more than two pages of the hub's list (50), so the card shows ten and `/o/:org/t/:task/todos` all, in
more than one page; the small task, whose few events let the browser's bounded walk open every text.
`task_changes`: the changes of the big task's urgency in the audit (`Seeder.task_changes`), more than one page of 100 of
its history, so `/o/:org/t/:task/history` opens at its head with older entries behind it.
`timeline_epics`, `timeline_links`: the epics of the first topic with their start and due dates (WM-22), more than the
timeline shows (ten) and more than one page of its full list `/o/:org/topics/:topic/timeline/all` (100), and the
`blocks` links between consecutive epics, every fifth one late, so the timeline draws its arrows.
`browser_actions`: the action record of the big session's browser, more than one page of 100 of its list page.
`credits`: the credit entries of the volume org, more than one page of 50; its usage covers the 30 days of the billing
page for `value_people` members (`Seeder.billing`).
`founder_passkeys`: the sign-in passkeys of the founder, more than the ten of the member's dialog.
`ended_agents`, `push_devices`: the ended agents and the push devices of the joined user (`Seeder.own_devices`).
`community_mutes`: the members muted in the community, more than one page of 100 of their list `/community/mutes`, which
a moderator alone reads (`web/e2e/volume/community.spec.ts` gives the browser user that role for its visit)."""
READ_CORE_SECONDS = 60.0
"""How often the core repository of `core_pulls` is marked read again (`Seeder.read_core`), the reader's interval."""
FLEET_ONLINE = 3
"""How many of the further devices of the fleet are online (the volume device itself stays offline)."""
FLEET_SAMPLE_SECONDS = 20.0
"""How often the VMs of the online fleet devices are sampled again (a sample older than 60 s is stale)."""
SUBSCRIPTION = credential_records.SUBSCRIPTION
VM_ROW = (
    "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)"
    " VALUES (%s, %s, %s, %s, 'golden-1', 4, 8192, 100, %s, %s)"
)
SAMPLE_ROW = (
    "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,"
    " mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state,"
    " cpus, mem_alarms, cpu_vm_ratio, cpu_platform_ratio)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s, %s, %s, %s)"
    " ON CONFLICT DO NOTHING"
)
DEVICE_CPU_PARTS = (2.4, 0.5)
"""The cores of the VMs and of the platform in every device sample of the fleet (HOST-CPU-SPLIT), less than its CPU."""
WORK_START_ROW = (
    "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, disk_mib, kind, created_at, expires_at,"
    " retry_at, reason, operation_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
FLEET_STEP = 300
"""The shortest step of the fleet's charts (`hub.fleet_device_step`, `hub.fleet_platform_step`): that of the range
`24h` the platform overview and a device's page open with."""
FLEET_STEP_HOURS = 25
"""How many hours of steps the data set holds back from now (`fleet_steps`): the range `24h` and an hour more."""
FLEET_CORES = 16
"""The CPU cores every device of the fleet reports, as its samples do."""
DEVICE_STEP_ROW = (
    "INSERT INTO hub.fleet_device_step (device_id, step, ts, measurements, figures, cpu_use_sum, memory_use_sum,"
    " disk_use_milli_sum, use_milli_sum, cores) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
)
PLATFORM_STEP_ROW = (
    "INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING"
)
STEP_CURSOR = (
    "UPDATE hub.fleet_step_cursor SET computed_through = GREATEST(computed_through, %s),"
    " backfill_before = LEAST(backfill_before, %s), backfill_done = true WHERE id = 1"
)
WORK_STARTS_PER_DEVICE = 14
"""Central work starts that wait for each device of the fleet (`work_starts`): each of the hub's six reasons twice,
and two not judged yet."""
GIB = 1024**3
Sample = tuple[str, str, str, str | None, float, int, str, int, list[str]]
"""A sampled entity of the fleet: kind, ID, device, session (a work VM's), CPU, memory in use, state, CPUs, memory
alarms."""
RELEASE_HEAD, RELEASE_BASE, RELEASE_MERGE = "c" * 40, "b" * 40, "d" * 40
"""The commits of `staging`, of `main` and of the merge of the open release pull request (`release`, `rollout`)."""
SECOND = "%Y-%m-%dT%H:%M:%SZ"
"""The form of the times of the deploy gate's texts."""
BATCH = 2_000
"""Events per `append_events` transaction."""
EXPIRES = timedelta(days=20)
GROUPED_FILES = 11
"""File changes that follow the one of the newest chat round (`Seeder.grouped_files`): a group of twelve."""
BIG = 64 * 1024
"""The contract's largest text of a message, tool input or result, whiteboard entry (64 KiB)."""
REPOSITORIES = 2_000
"""Repositories of the largest operation result (about 160 KB of JSON: close to the 256 KiB ciphertext bound)."""
#: Issues of the operation that answered with a list: the largest page of `github.list_issues`.
ISSUES = 100
#: Custom fields of a topic: the bound of `topic.fields`.
FIELDS = 50
LABELS = 20
VALUE_MODELS = (
    ("claude-opus-5-5", 15),
    ("claude-sonnet-5-5", 3),
    ("claude-haiku-5-5", 1),
    ("claude-fable-5-2", 10),
    ("claude-opus-4-8", 15),
    ("deepseek/deepseek-v4-pro", 2),
)
"""The models of the volume org's token hours with their value in micro-USD per token (`Seeder.value`); every
fiftieth task's first hour has no model (the unknown model of the list)."""
VALUE_PRICES = (
    ("pro", 18_000_000, 20_000_000),
    ("max_5x", 90_000_000, 100_000_000),
    ("max_20x", 180_000_000, 200_000_000),
    ("team_standard", 25_000_000, 30_000_000),
    ("team_premium", 110_000_000, 125_000_000),
    ("enterprise", 110_000_000, 120_000_000),
    ("openai_plus", 18_000_000, 20_000_000),
    ("openai_pro_100", 90_000_000, 100_000_000),
    ("openai_pro_200", 180_000_000, 200_000_000),
    ("openai_pro_500", 450_000_000, 500_000_000),
    ("openai_business_standard", 25_000_000, 30_000_000),
    ("openai_business_premium", 90_000_000, 100_000_000),
    ("openai_enterprise", 110_000_000, 120_000_000),
    ("openai_edu", 15_000_000, 18_000_000),
)
"""The monthly prices per tier in micro-USD: one from before the 30 days, one set inside them (a price change):
every tier of the hub, so the assumptions page is measured at its longest."""
VALUE_TIERS = ("pro", "max_5x", "max_20x", "team_standard", "team_premium", "enterprise")
"""The tiers of the counted `claude_subscription` records, in turn."""
VALUE_PROGRAM_TIER = "openai_pro_200"
"""The tier of the counted `openai_subscription` record (`Seeder.value_usage`), one of `VALUE_PRICES`."""
VALUE_SPAN_HOURS = 29 * 24
"""The token hours lie within the last 29 days, inside the 30 days of the volume specs."""
SLOTS_PER_DAY = 288
"""Five-minute slots of `hub.subscription_usage` per day."""
SESSION_SLOTS = 12
"""A session of the usage rows lasts an hour (twelve slots)."""
NO_READING = (
    "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at)"
    " VALUES (%s, %s, 'no_device', now())"
)
"""The outcome of a seeded subscription's measurement (ADR-1892 section 6d); the hub lists and counts none without."""
UNREAD = (
    "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at)"
    " SELECT c.id, c.owner_id, 'no_device', now() FROM hub.credential c"
    " WHERE c.owner_id = %s AND c.kind IN ('claude_subscription', 'openai_subscription') AND NOT c.is_primary"
    " AND NOT EXISTS (SELECT 1 FROM hub.subscription_quota q WHERE q.credential_id = c.id)"
    " ON CONFLICT (credential_id) DO NOTHING"
)
"""The same outcome for every further subscription of an owner that has no reading; the hub's own job may have written
it before (`agent_hub.subscriptions.outcomes`)."""
VALUE_USAGE = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT r.id, r.owner, r.owner, %(org)s,"
    " (%(prefix)s || lpad(to_hex(n / %(session_slots)s), 8, '0') || lpad(to_hex(k), 8, '0'))::uuid,"
    " %(top)s - n * interval '5 minutes', 1 + (n + k) %% 5, 1000 + (n * 7 + k * 13) %% 9000, 100 + (n + k) %% 900,"
    " 5000 + (n * 11 + k) %% 50000, (n + k) %% 2000"
    " FROM generate_series(0, %(slots)s - 1) n CROSS JOIN generate_series(0, %(sessions)s - 1) k"
    " JOIN unnest(%(ids)s::uuid[], %(owners)s::uuid[]) WITH ORDINALITY AS r(id, owner, i)"
    " ON r.i = k %% cardinality(%(ids)s::uuid[]) + 1"
)
"""`sessions` usage rows of `org` in each of `slots` five-minute slots back from `top`, the sessions taking the records
`ids` (owners `owners`, each the person of its rows) in turn; a session lasts `SESSION_SLOTS` slots, its ID is
`prefix` (16 hex digits) with its number and place (no session row: the task pages keep their data)."""


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class _DeployContext:
    """What `agent_hub.deploy.entries.append` uses of the hub's context: the pool and the clock."""

    pool: Pool

    def clock(self) -> datetime:
        return now()


class DirectorLike(Protocol):
    """What the seeder uses of `hub_test_director.Director`."""

    hub: str
    pool: Pool
    identities: dict[str, Identity]

    def append(self, *bodies: Json) -> int: ...

    def create_device(self, online: bool, pool_ready: int, free: int = ..., exclusive: bool = ...) -> str: ...

    def certified_seq(self, device_id: str) -> int: ...

    def hub_key(self) -> Json: ...


@dataclass
class Actor:
    id: str
    kind: str
    identity: Identity

    @property
    def appender(self) -> Appender:
        return Appender(self.id, self.kind)


@dataclass
class Org:
    """The volume org as its founder knows it: the entries, the scope keys and the workgroup."""

    id: str
    wg: str
    founder: Actor
    entries: list[Json] = field(default_factory=list)
    keys: dict[tuple[str, str, int], bytes] = field(default_factory=dict)

    def body(self, entry_type: str, by: Actor, **fields: object) -> Json:
        return {
            "org": self.id,
            "seq": len(self.entries),
            "prev": entry_hash(self.entries[-1]) if self.entries else "",
            "type": entry_type,
            "by": by.id,
            "ts": format_time(now()),
            "v": 1,
            **fields,
        }

    def add(self, entry_type: str, by: Actor, invite: Any = None, **fields: object) -> Json:
        entry = sign_log_entry(self.body(entry_type, by, **fields), by.identity.sig, invite)
        self.entries.append(entry)
        return entry

    def wrap(self, wrapper: Actor, scope: str, scope_id: str, recipient: str, kem_public: bytes) -> Json:
        sealed = wrap_format.wrap_key(
            kem_public, scope=scope, scope_id=scope_id, epoch=1, recipient=recipient, key=self.keys[scope, scope_id, 1]
        )
        signature = wrap_format.sign_wrap(
            wrapper.identity.sig, scope=scope, scope_id=scope_id, epoch=1, recipient=recipient, wrap=sealed
        )
        return {
            "scope": scope,
            "scope_id": scope_id,
            "epoch": 1,
            "recipient_id": recipient,
            "wrap": sealed,
            "sig": signature,
        }

    def seal(
        self, author: Actor, kind: str, body: object, *, scope: str = "wg", at: datetime | None = None, **header: str
    ) -> Json:
        """A sealed, signed event of `author`; `at`: its time (default: now). A tool call or a file change is reduced to
        its metadata and marked, as the runner seals it (`agent_guest.contentfree`): the hub refuses it otherwise."""
        scope_id = self.wg if scope == "wg" else self.id
        if kind in contentfree.KINDS and isinstance(body, dict):
            body = contentfree.record_body(kind, body)
            header = {**header, "ref": contentfree.MARK}
        fields = event_format.new_header(
            id=str(uuid7()),
            org=self.id,
            scope=scope,
            scope_id=scope_id,
            epoch=1,
            author=author.id,
            kind=kind,
            ts=format_time(at or now()),
            lh=len(self.entries) - 1,
            **({"wg": self.wg} if scope == "wg" else {}),
            **header,
        )
        return event_format.seal_event(self.keys[scope, scope_id, 1], fields, body_json(body), author.identity.sig)


def insert_user(connection: Connection, actor: Actor, at: datetime) -> None:
    """A user principal with its registered identity (public keys only)."""
    connection.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', %s)", (actor.id, at))
    connection.execute(
        "INSERT INTO hub.user_identity (user_id, kem_pub, sig_pub, recovery_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        (actor.id, actor.identity.kem_public(), actor.identity.sig_public(), secrets.token_urlsafe(16), at),
    )


FEATURES = (
    "log.admit",
    "log.org_assign",
    "log.policy",
    "log.support",
    "log.trust",
    "log.capacity",
    "vm.choice",
    "github.identities",
)
"""What the seeded devices announced, like a current runner (`agent_runner.sync.ws.FEATURES`): the volume specs
append platform-log entries that wait for every active device's feature (ADR-060, ADR-096)."""


def insert_org_device(connection: Connection, actor: Actor, org: str, at: datetime) -> None:
    """An org device principal with its own keys (enrolled, waiting for its `accept`), running a current runner: its
    features, the hub's minimum runner version (`agent_hub.device.runner_version.MINIMUM`, stored through the hub's
    `record` as the live channel stores it, KONZEPT E-89), so no device list of the data set shows it as outdated, and
    the device class sold (`agent_hub.vm_size.SOLD`, ADR-1085 D15), like every device of the double."""
    connection.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (actor.id, at))
    connection.execute(
        "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os, arch,"
        " capacity, updated_at, features, vm_class)"
        " VALUES (%s, 'org', %s, %s, %s, 'active', %s, '0.1.0', 'linux', 'x86_64', %s, %s, %s, %s)",
        (
            actor.id,
            actor.identity.kem_public(),
            actor.identity.sig_public(),
            org,
            at,
            Jsonb({}),
            at,
            list(FEATURES),
            vm_size.SOLD,
        ),
    )
    runner_version.record(connection, actor.id, runner_version.Reported(runner_version.MINIMUM))


def p256_point() -> bytes:
    """The uncompressed public point of a fresh P-256 key, whose private half nobody keeps."""
    key = ec.generate_private_key(ec.SECP256R1()).public_key()
    return key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


def chunks[T](items: Sequence[T], size: int = BATCH) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


NEVER_SEEDED = {
    "list:task.ci.waiting": (
        "a check waits for a device only while the hub itself runs the checks of a pull request, and the volume hub"
        " runs none"
    ),
    "list:settings.github": (
        "a GitHub account of the member is sealed by a device after a sign-in at GitHub (ADR-078): the member has none"
    ),
    "list:github.company": (
        "a company account is a GitHub App an admin registers with the agent tool (ADR-681), so the volume org has none"
    ),
    "chat:session.input": (
        "the hub takes no session.input since the local session was removed (ADR-484); the volume data set has none"
    ),
    "list:home.deploys": (
        "the volume data set holds no deploy target (a target needs a device's keys), so no deploy request waits"
    ),
    "list:home.github-quota": (
        "the volume data set holds no quota of a GitHub identity (executors report it), so the list of the identities"
        " is empty"
    ),
    "list:subscriptions.org-waiting": (
        "the volume data set holds no subscription owned by an organization (ADR-1892), so the list of the waiting"
        " ones of an organization is empty"
    ),
    "list:settings.confirmations": (
        "an open confirmation needs a request of an agent of the member and ends after minutes (ADR-1750): none waits"
    ),
    "list:subscriptions.paused": (
        "the volume data set has no readings of a quota below a threshold, so no task is held by its urgency (ADR-1148)"
    ),
    "list:settings.mailboxes": (
        "a mailbox is a record the member's client seals after a sign-in at the mail provider: the member has none"
    ),
    "list:settings.mailboxes.workgroups": (
        "the workgroups of a mailbox need a mailbox, and the member has none (`list:settings.mailboxes`)"
    ),
    "list:billing.prices": (
        "a price list in force switches the billing of the whole volume hub on, so the data set holds none"
    ),
    "list:platform.ops-sources": (
        "an operations source is an address outside the hub that it probes (ADR-4755), so the volume hub registers none"
    ),
}
"""Covered ids the data set never contains, with the reason (listed in `web/e2e/volume/gaps.ts` `UNSEEDABLE`)."""


@dataclass
class DeployBox:
    """A deploy target of the volume workgroup with the keys of its receiving device (`Seeder.deploy_box`)."""

    id: str
    device_sig: Ed25519PrivateKey
    recipients: dict[str, bytes]
    """Who opens the device's entries: the reader of the workgroup."""
    both: dict[str, bytes]
    """Who opens a person's entries: the reader and the device."""
    context: HubContext

    def device_line(self) -> str:
        return deploy_sshsig.ed25519_key_line(ed25519_public_raw(self.device_sig))

    def store(self, kind: str, meta: Json, body: Json, to: dict[str, bytes], by: UUID | None) -> int:
        """One entry of the mailbox, sealed as ADR-849 section 3.4 says; its `seq`."""
        header = {
            "enc_alg": deploy_mailbox.ENC_ALG,
            "id": str(uuid7()),
            "kind": kind,
            "meta": meta,
            "target": self.id,
            "ts": format_time(now()),
            "v": 1,
        }
        entry = deploy_mailbox.seal_entry(header, body, to)
        found = deploy_entries.append(self.context, target_id=UUID(self.id), kind=kind, entry=entry, by_user=by)
        return found.seq

    def propose(self, text: str, not_after: str) -> tuple[int, str]:
        """The device's proposal of `text`, signed as `ssh-keygen -Y sign` signs it; its `seq` and signature."""
        sig = deploy_sshsig.sign_ed25519(self.device_sig, text.encode("ascii"), deploy_sshsig.NS_PROPOSAL)
        meta = {"not_after": not_after, "request": deploy_mailbox.request_id(text)}
        return self.store("proposal", meta, {"sig": sig, "text": text, "v": 1}, self.recipients, None), sig

    def report(self, text: str) -> None:
        """The device's signed status."""
        sig = deploy_sshsig.sign_ed25519(self.device_sig, text.encode("ascii"), deploy_sshsig.NS_STATUS)
        self.store("status", {"deployed": ""}, {"sig": sig, "text": text, "v": 1}, self.recipients, None)


class Seeder:
    """Builds the volume data set once per hub and serves the follow-up routes (module docstring)."""

    def __init__(self, director: DirectorLike, snapshot: Callable[[Json], None] | None = None) -> None:
        self.director = director
        self.snapshot = snapshot
        """Called with the exported state once the data set is complete, before any follow-up route changes it."""
        self.finished: Callable[[], None] | None = None
        """Called once when the seed has ended, done or failed (after the snapshot, before the lane serves)."""
        self.pool = director.pool
        self.lock = threading.Lock()
        self.state: Json = {"state": "idle"}
        self.org: Org | None = None
        self.device: Actor | None = None
        self.live: list[tuple[str, str]] = []
        self.workvm: bool | None = None
        self.unseedable: dict[str, str] = dict(NEVER_SEEDED)
        self.live_written = 0
        """Live events stored and announced so far (the spec relates what the page received to it)."""
        self.root_key = b""
        self.community_key: tuple[int, bytes] | None = None
        """The community epoch and key the founder holds (it serves the key requests of the lane)."""
        self.fleet_seeded = False
        self.fleet_samples: list[Sample] = []
        """The device and VM samples of the online fleet devices, written again every `FLEET_SAMPLE_SECONDS`."""

    # --- routes ---

    def start(self, counts: Mapping[str, int], root_key: bytes) -> Json:
        with self.lock:
            if self.state["state"] == "idle":
                self.state = {"state": "running"}
                self.root_key = root_key
                wanted = {**COUNTS, **{key: int(value) for key, value in counts.items() if key in COUNTS}}
                threading.Thread(target=self._run, args=(wanted,), daemon=True).start()
            return dict(self.state)

    def status(self) -> Json:
        with self.lock:
            return dict(self.state)

    def _run(self, counts: dict[str, int]) -> None:
        started = time.monotonic()
        try:
            data = self.seed(counts)
            data["seconds"] = round(time.monotonic() - started, 1)
            if self.snapshot is not None and counts == COUNTS:  # a shrunk data set is never cached
                try:
                    self.snapshot(self.export({"state": "done", "data": data}))
                except Exception as error:  # the seed stands; only the next run seeds again
                    print(f"volume: the data set could not be cached: {error}", flush=True)
            with self.lock:
                self.state = {"state": "done", "data": data}
            # the seeding lock goes now, with the entry or without one (no `pg_dump` on the device): a lane waiting for
            # it restores the entry or seeds itself instead of waiting for the end of this lane
            finished, self.finished = self.finished, None
            if finished is not None:
                finished()
            self.serve_forever()
        except Exception as error:  # the spec reads the message
            with self.lock:
                self.state = {
                    "state": "failed",
                    "error": f"{type(error).__name__}: {error}",
                    "trace": traceback.format_exc(limit=-4),
                }
        finally:
            if self.finished is not None:
                self.finished()

    # --- helpers ---

    def store(self, author: Actor, events: Sequence[Json], *, live: bool = False) -> list[StoredEvent]:
        """`append_events` in transactions of `BATCH` events (announced only for live load)."""
        stored: list[StoredEvent] = []
        for part in chunks(events):
            with self.pool.connection() as connection, connection.transaction():
                stored.extend(append_events(connection, part, author.id, now=now(), root_key=self.root_key))
        if live:
            announce(stored)
        return stored

    def batch(
        self,
        by: Actor,
        first: int,
        *,
        wraps: Sequence[Json] = (),
        events: Sequence[Json] = (),
        extra: Callable[[Connection, AppendResult], None] | None = None,
    ) -> None:
        assert self.org is not None
        with self.pool.connection() as connection, connection.transaction():
            append_batch(
                connection,
                org_id=UUID(self.org.id),
                appender=by.appender,
                expected_seq=first,
                entries=self.org.entries[first:],
                wraps=list(wraps),
                events=list(events),
                now=now(),
                root_key=self.root_key,
                extra=extra,
            )

    def invite_rows(self, invites: Sequence[tuple[str, str, int, bytes | None]], founder: Actor) -> Callable[..., None]:
        """The `extra` step that stores invitation rows `(invite_id, kind, seq, package)` with their entries."""
        assert self.org is not None
        org = self.org.id

        def extra(connection: Connection, _result: AppendResult) -> None:
            at = now()
            with connection.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO hub.invite (id, scope, kind, org_id, log_seq, created_by, created_at, expires_at,"
                    " package_ct) VALUES (%s, 'org', %s, %s, %s, %s, %s, %s, %s)",
                    [(item[0], item[1], org, item[2], founder.id, at, at + EXPIRES, item[3]) for item in invites],
                )

        return extra

    # --- the data set ---

    def seed(self, counts: dict[str, int]) -> Json:
        founder = Actor(str(uuid7()), "user", Identity.generate())
        org = Org(str(uuid7()), str(uuid7()), founder)
        self.org = org
        org.keys = {("org", org.id, 1): secrets.token_bytes(32), ("wg", org.wg, 1): secrets.token_bytes(32)}
        timings: dict[str, float] = {}
        mark = time.monotonic()

        def lap(name: str) -> None:
            nonlocal mark
            timings[name] = round(time.monotonic() - mark, 1)
            mark = time.monotonic()

        self.create_org(founder, org)
        lap("org")
        members = self.members(founder, org, counts)
        lap("members")
        shared = self.shared_subscriptions(org, members, counts["shared_subscriptions"])
        lap("shared subscriptions")
        tasks = self.tasks(founder, org, counts["tasks"], 2 + counts["live_sessions"])
        lap("tasks")
        big = self.chat_task(
            founder, org, tasks[0], counts["chat_per_kind"], big_items=True, browser=counts["browser_actions"]
        )
        lap("chat")
        small = self.chat_task(founder, org, tasks[1], counts["small_per_kind"], big_items=False)
        lap("small chat")
        tree = self.subagents(org, tasks[0], big["session"], counts["subagent_depth"], counts["subagent_siblings"])
        lap("subagents")
        boards = self.whiteboards(founder, org, tasks[0], counts["whiteboard_entries"], counts["whiteboard_versions"])
        lap("whiteboards")
        self.live = [
            (tasks[2 + index], self.session(org, tasks[2 + index])) for index in range(counts["live_sessions"])
        ]
        self.pr_links(
            founder, org, tasks[:2], counts["pr_links"],
            members=members, others=(counts["pr_links_unknown"], counts["pr_links_ended"]),
        )  # fmt: skip
        lap("pr links")
        self.links_and_changes(founder, org, tasks, counts)
        lap("task links and changes")
        self.log_queries(founder, org, tasks[0], big["session"], counts["log_queries"])
        lap("log queries")
        self.monitors(org, tasks, counts["monitors"])
        lap("monitors")
        self.value(org, tasks[2 + counts["live_sessions"] :], [member.id for member in members], shared, counts)
        lap("ai value")
        self.accounts(founder, org, [member.id for member in members], counts)
        lap("ai value usage, billing and passkeys")
        self.core_pulls(
            org,
            tasks[0],
            counts["core_pulls"],
            starts=(founder, counts["ci_starts"]),
            list_rows=counts["core_list_rows"],
            notes=counts["pull_notes"],
            runs=counts["measuring_runs"],
        )
        lap("core pulls")
        self.pull_settings(org, founder, [member.id for member in members], counts)
        lap("pull overview, merges and release")
        topic = self.work_management(founder, org, tasks, [founder.id, *(member.id for member in members)], counts)
        rule = self.rules_and_todos(founder, org, topic, tasks, counts)
        lap("children, watchers, work logs, topics, automation rules and to-dos")
        self.platform_invites(counts["platform_invites"])
        lap("platform invites")
        self.community(founder, counts["community_messages"], members[: counts["community_mutes"]])
        lap("community")
        return {
            "org": org.id,
            "wg": org.wg,
            "founder": founder.id,
            "device": self.device.id if self.device else None,
            "big_task": tasks[0],
            "big_session": big["session"],
            "big_child": big["child"],
            "big_operation": big["operation"],
            "listed_operation": big["listed"],
            "small_task": tasks[1],
            "small_session": small["session"],
            "deep_session": tree,
            "whiteboard_entry": boards["history"],
            # the deploy target and its open request (`deploy_target`, `deploy_request`), then that of the release
            # with the line of its device's key (`release_target`, `release_device`)
            **self.deploy(founder, org, counts["deploy_signatures"], counts["deploy_retired"]),
            **self.rollout(founder, org, counts["core_pulls"], counts["release_devices"]),
            "topic": topic,
            "rule": rule,
            "members": len(members),
            "unseedable": self.unseedable,
            "counts": counts,
            "timings": timings,
        }

    def genesis(self, founder: Actor, org: Org, name: str, *, private_invite: str | None = None) -> None:
        """A new org of a new founder through the orgs area (`create_org`): the founder's principal, the genesis entry,
        the founder's wraps and the three profiles; with `private_invite` (a platform invitation, bound to the founder
        here as its registration binds it) a private one."""
        at = now()
        with self.pool.connection() as connection, connection.transaction():
            insert_user(connection, founder, at)
            if private_invite is not None:
                connection.execute(
                    "UPDATE hub.invite SET registered_user = %s, registered_at = %s WHERE id = %s",
                    (founder.id, at, private_invite),
                )
        genesis = org.add(
            "genesis",
            founder,
            subject=founder.id,
            pub=founder.identity.public(),
            default_wg=org.wg,
            private=private_invite is not None,
        )
        kem = founder.identity.kem_public()
        wraps = [org.wrap(founder, "org", org.id, founder.id, kem), org.wrap(founder, "wg", org.wg, founder.id, kem)]
        events = [
            org.seal(founder, "org.profile", {"name": name}, scope="org"),
            org.seal(founder, "wg.profile", {"name": f"{name} work"}, scope="org", wg=org.wg),
            org.seal(founder, "member.profile", {"display_name": f"{name} founder"}, scope="org", ref=founder.id),
        ]
        with self.pool.connection() as connection, connection.transaction():
            create_org(
                connection,
                appender=founder.appender,
                genesis=genesis,
                wraps=wraps,
                events=events,
                platform_invite_id=private_invite,
                now=now(),
                root_key=self.root_key,
            )

    def create_org(self, founder: Actor, org: Org) -> None:
        self.genesis(founder, org, "Volume")
        # platform access (operator) and the platform device of the sessions (offline: never a candidate of others)
        self.director.append({"type": "org_platform_access", "org": org.id, "granted": True})
        device_id = self.director.create_device(False, 0, 0, exclusive=False)
        self.device = Actor(device_id, "device", self.director.identities[device_id])
        first = len(org.entries)
        org.add(
            "device_assign", founder, device=device_id, wg=org.wg, platform_seq=self.director.certified_seq(device_id)
        )
        wrap = org.wrap(founder, "wg", org.wg, device_id, self.device.identity.kem_public())
        self.batch(founder, first, wraps=[wrap])

    def members(self, founder: Actor, org: Org, counts: Mapping[str, int]) -> list[Actor]:
        """Members and org devices (invited and accepted) and open invitations at the cap."""
        at = now()
        users = [Actor(str(uuid7()), "user", Identity.generate()) for _ in range(counts["members"])]
        devices = [Actor(str(uuid7()), "device", Identity.generate()) for _ in range(counts["org_devices"])]
        with self.pool.connection() as connection, connection.transaction():
            for user in users:
                insert_user(connection, user, at)
            for device in devices:
                insert_org_device(connection, device, org.id, at)
        expires = format_time(at + EXPIRES)
        first = len(org.entries)
        rows: list[tuple[str, str, int, bytes | None]] = []
        found: dict[str, invite_format.InviteSecrets] = {}
        for actor in [*users, *devices]:
            code = invite_format.invite_secrets(invite_format.generate_code())
            found[actor.id] = code
            fields: Json = {"invite_id": code.invite_id, "pk_inv": code.pk_inv, "kind": actor.kind}
            if actor.kind == "user":
                fields.update(role="member", wgs={})
            else:
                fields["wgs"] = {org.wg: "device"}
            org.add("invite", founder, **fields, expires=expires)
            rows.append((code.invite_id, actor.kind, len(org.entries) - 1, None))
        for number in range(counts["org_invites"]):
            code = invite_format.invite_secrets(invite_format.generate_code())
            if number % 3 == 0:  # open device invitations (the device list's own invitation list)
                org.add("invite", founder, invite_id=code.invite_id, pk_inv=code.pk_inv, kind="device",
                        wgs={org.wg: "device"}, expires=expires)  # fmt: skip
                rows.append((code.invite_id, "device", len(org.entries) - 1, None))
                continue
            org.add(
                "invite",
                founder,
                invite_id=code.invite_id,
                pk_inv=code.pk_inv,
                kind="user",
                role="member",
                wgs={},
                expires=expires,
            )
            rows.append((code.invite_id, "user", len(org.entries) - 1, None))
        self.batch(founder, first, extra=self.invite_rows(rows, founder))
        for index, actor in enumerate([*users, *devices]):
            code = found[actor.id]
            first = len(org.entries)
            org.add(
                "accept",
                actor,
                code.signing,
                invite_id=code.invite_id,
                subject=actor.id,
                kind=actor.kind,
                pub=actor.identity.public(),
            )
            events = []
            if actor.kind == "user":
                name = {"display_name": f"Member {index:04d} with a rather long display name"}
                events.append(org.seal(actor, "member.profile", name, scope="org", ref=actor.id))
            self.batch(actor, first, events=events)
        return users

    def tasks(self, founder: Actor, org: Org, count: int, working: int) -> list[str]:
        """`count` tasks of the workgroup (rows without content, titles as sealed `task.meta` events), newest first."""
        start = now() - timedelta(days=30)
        ids = [str(uuid7(int((start + timedelta(minutes=index)).timestamp() * 1000))) for index in range(count)]
        ids.reverse()
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            rows = []
            for index, task in enumerate(ids):
                at = start + timedelta(minutes=count - index)
                state = "working" if index < working else "idle"
                rows.append((task, org.id, org.wg, founder.id, state, at, at, at))
            cursor.executemany(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )
            cursor.executemany(
                "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id)"
                " VALUES (%s, 1, %s, NULL, %s, %s)",
                [(row[0], row[4], row[5], founder.id) for row in rows],
            )
        titles = [
            org.seal(
                founder, "task.meta", {"title": f"Volume task {index:05d} - refactor module {index % 97}"}, task=task
            )
            for index, task in enumerate(ids)
        ]
        self.store(founder, titles)
        return ids

    def session(self, org: Org, task: str, parent: str | None = None, depth: int = 0) -> str:
        """A working session of the task on the volume device (a row without content)."""
        assert self.device is not None
        session = str(uuid7())
        at = now()
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
                " state, model_access, created_at, ready_at, first_working_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'working', 'platform', %s, %s, %s)",
                (session, task, org.id, org.wg, org.founder.id, self.device.id, parent, depth, at, at, at),
            )
            connection.execute(
                "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
                " VALUES (%s, 1, 'working', NULL, %s, %s, %s)",
                (session, at, at, self.device.id),
            )
        return session

    def chat_task(
        self, founder: Actor, org: Org, task: str, per_kind: int, *, big_items: bool, browser: int = 0
    ) -> Json:
        """`per_kind` items of every chat kind in one task, interleaved (so every window shows every kind), after
        `browser` entries of the action record of its session's browser (no item of the chat)."""
        assert self.device is not None
        device = self.device
        session = self.session(org, task)
        child = self.session(org, task, session, 1)
        self.work_devices(org, device, task, session, browser)
        prompts: list[Json] = []
        device_events: list[Json] = []
        operations: list[tuple[str, int]] = []
        marks: list[int] = []  # device events after each round (prompts are stored between the rounds)
        for index in range(per_kind):
            prompts.append(
                org.seal(founder, "prompt", {"text": f"Prompt {index}: continue", "attachments": []}, task=task)
            )
            kinds: list[tuple[str, object, str, str]] = [
                (
                    "session.output",
                    {
                        "message_id": f"m{index}",
                        "role": "assistant",
                        "turn": index + 1,
                        "text": f"## Step {index}\n\nSome **Markdown** of answer {index}.",
                    },
                    session,
                    "",
                ),
                (
                    "session.tool",
                    {
                        "tool_use_id": f"t{index}",
                        "name": "Bash",
                        "input_summary": f"cat file{index}",
                        "input": json.dumps({"command": "cat", "command_lines": 1, "description": f"cat file{index}"}),
                        "result_summary": "",
                        "result_lines": 1,
                        "is_error": False,
                        "duration_ms": 10,
                    },
                    session,
                    "",
                ),
                (
                    "session.file",
                    {"path": f"repo/dir{index % 37}/file{index}.txt", "op": "write", "sha256": "0" * 64, "size": 3},
                    session,
                    "",
                ),
                (
                    "session.hook",
                    {"event": "PreToolUse", "tool": "Bash", "decision": "deny", "reason": f"network {index}"},
                    session,
                    "",
                ),
                ("session.status", {"state": "failed", "reason": "oom"}, session, ""),
                ("session.error", {"code": "recorder_failed"}, session, ""),
                # the line of the hub's order "fix merge conflicts" (ADR-1088 section 10)
                (
                    "pr.fix_instruction",
                    {
                        "order_id": str(uuid7()),
                        "repo": "volume-org/repository-00000",
                        "number": index + 1,
                        "head_sha": f"{index:040x}",
                        "base_ref": "develop",
                        "base_sha": f"{index + 1:040x}",
                        "instruction_version": 3,
                        "priority": 1,
                        "session_id": session,
                    },
                    session,
                    "",
                ),
                (
                    "session.output",
                    {
                        "message_id": f"c{index}",
                        "role": "assistant",
                        "turn": index + 1,
                        "text": f"Subagent answer {index}",
                    },
                    child,
                    "",
                ),
            ]
            kinds[3:3] = [("session.file", body, session, "") for body in self.grouped_files(index, per_kind)]
            at = format_time(now())
            workvm: list[tuple[str, object, str, str]] = []
            workvm.append(
                (
                    "workvm.run",
                    {"workvm_id": "wvm-0000beef", "job_id": f"j-{index:012x}", "kind": "exec",
                     "command": f"make test {index}", "state": "exited", "exit_code": 0, "started_at": at,
                     "ended_at": at, "duration_ms": 1200, "output": f"ok {index}\n", "output_bytes": 8},
                    session,
                    "",
                )
            )  # fmt: skip
            workvm.append(
                (
                    "workvm.state",
                    {"workvm_id": "wvm-0000beef", "state": "created" if index % 2 else "deleted", "scope": "task",
                     "size": "standard", "cpus": 4, "memory_mib": 8192, "disk_gib": 50, "implicit": True,
                     "reason": None if index % 2 else "released", "started_at": at,
                     "ended_at": None if index % 2 else at, "runtime_ms": 1000},
                    session,
                    "",
                )
            )  # fmt: skip
            workvm.append(
                (
                    "test.run",
                    {"run_id": f"tr-{index:012x}", "operation_id": str(uuid7()), "kind": "unit",
                     "command": f"pytest -q {index}", "cwd": "/workspace", "size": "standard", "state": "passed",
                     "exit_code": 0, "started_at": at, "ended_at": at, "duration_ms": 4200, "ready_ms": 1900,
                     "summary": {"passed": 15, "failed": 0, "skipped": 1, "errors": None}, "log": None,
                     "tail": f"15 passed, 1 skipped ({index})\n", "reason": None},
                    session,
                    "",
                )
            )  # fmt: skip
            workvm.append(
                (
                    "browser.state",
                    {"browser_id": f"br-{index:012x}", "operation_id": str(uuid7()), "implicit": False,
                     "state": "closed", "workvm_id": "wvm-0000beef", "reason": "browser_idle",
                     "url": f"https://example.com/{index}", "actions": 31, "ready_ms": 2400, "idle_seconds": 600,
                     "opened_at": at, "closed_at": at},
                    session,
                    "",
                )
            )  # fmt: skip
            workvm.append(
                (
                    "mac.state",
                    {"mac_id": f"mac-{index:08x}", "state": "released", "scope": "task",
                     "purpose": f"Build the iOS app {index}", "box": "mini-01", "model": "Mac mini (M6)",
                     "chip": "Apple M6", "position": None, "reason": "released", "until": at, "started_at": at,
                     "ended_at": at, "runtime_ms": 3600000},
                    session,
                    "",
                )
            )  # fmt: skip
            # one CI run per round, its `ref` a new run: the tab "CI" of the volume task (ADR-691)
            workvm.append(
                (
                    "ci.check",
                    {"repo": "volume-org/repository-00000", "number": index + 1, "sha": f"{index:040x}",
                     "check": "unit", "state": "passed", "reason": None, "check_id": f"ck-{index:012x}",
                     "job_id": None, "queued_at": at, "started_at": at, "ended_at": at, "duration_ms": 4200,
                     "exit_code": 0, "summary": {"passed": 15, "failed": 0, "skipped": 1, "errors": None},
                     "log": None},
                    session,
                    str(uuid7()),
                )
            )  # fmt: skip
            if self.workvm:
                kinds.extend(workvm)
            operation = str(uuid7())
            operations.append((operation, index))
            kinds.append(
                (
                    "operation.params",
                    {"operation_id": operation, "type": "github.list_repositories", "params": {}},
                    session,
                    operation,
                )
            )
            kinds.append(
                (
                    "operation.result",
                    {"operation_id": operation, "status": "succeeded", "result": {"repositories": []}},
                    session,
                    operation,
                )
            )
            device_events.extend(self.round_events(org, device, task, kinds))
            marks.append(len(device_events))
        largest = listed = ""
        if big_items:
            line = "x" * BIG
            markdown = ("A long paragraph of **Markdown** text. " * 1700)[:BIG]
            device_events.extend(
                org.seal(device, kind, body, task=task, session=session)
                for kind, body in (
                    ("session.output", {"message_id": "big-line", "role": "assistant", "turn": 1, "text": line}),
                    ("session.output", {"message_id": "big-md", "role": "assistant", "turn": 1, "text": markdown}),
                    (
                        "session.tool",
                        {
                            "tool_use_id": "big",
                            "name": "Bash",
                            "input_summary": "big",
                            "input": json.dumps({"command": "cat", "command_lines": 1, "description": "big"}),
                            "result_summary": "",
                            "result_lines": BIG,
                            "is_error": False,
                            "duration_ms": 1,
                        },
                    ),
                    ("session.file", {"path": "repo/big.txt", "op": "write", "sha256": "2" * 64, "size": BIG}),
                )
            )
            listed = self.listed_issues(org, device, task, session, device_events)
            operations.append((listed, per_kind))
            largest = str(uuid7())
            operations.append((largest, per_kind + 1))
            repositories = [
                {"repo": f"volume-org/repository-{n:05d}", "default_branch": "main", "private": False, "allowed": True}
                for n in range(REPOSITORIES)
            ]
            for kind, body in (
                ("operation.params", {"operation_id": largest, "type": "github.list_repositories", "params": {}}),
                (
                    "operation.result",
                    {"operation_id": largest, "status": "succeeded", "result": {"repositories": repositories}},
                ),
            ):
                device_events.append(org.seal(device, kind, body, task=task, session=session, ref=largest))
        # interleaved in small steps, as they arrive in a real task: every page of the timeline holds prompts, too
        # (in storage order, `scope_seq`: the device events of five rounds, then their prompts - so the newest page of
        # the task, read first by the chat, holds prompts as well)
        step = 5
        for start in range(0, len(prompts), step):
            end = len(device_events) if start + step >= len(prompts) else marks[start + step - 1]
            self.store(device, device_events[marks[start - 1] if start else 0 : end])
            self.store(founder, prompts[start : start + step])
        self.operation_rows(org, task, session, operations, {listed: "github.list_issues"})
        if big_items:
            self.charges(org, task, [session, child], per_kind)
        # a later main session (a restart of the task): its countdown item comes last in the timeline
        self.session(org, task)
        return {
            "session": session,
            "child": child,
            "operation": largest or operations[-1][0],
            "listed": listed or operations[-1][0],
        }

    def work_devices(self, org: Org, device: Actor, task: str, session: str, browser: int) -> None:
        """Learns once whether the hub takes the events of work VMs and browsers (`workvm`), and stores `browser`
        entries of the action record of the session's browser where it does."""
        if self.workvm is None:
            self.workvm = self.accepts_workvm(org, task, session)
        if self.workvm:
            self.store(device, self.browser_record(org, device, task, session, browser))

    @staticmethod
    def browser_record(org: Org, device: Actor, task: str, session: str, count: int) -> list[Json]:
        """`count` sealed entries of the action record of one browser of the session (ADR-085), every tenth failed."""
        tools = (("browser_navigate", "navigate"), ("browser_click", "click"), ("browser_type", "type"))
        found = []
        for index in range(count):
            tool, action = tools[index % len(tools)]
            failed = index % 10 == 9
            body = {
                "browser_id": "br-00000000beef",
                "seq": index + 1,
                "tool": tool,
                "action": action,
                "target": None if tool == "browser_navigate" else f"e{index}",
                "text": f"Text {index}" if tool == "browser_type" else None,
                "url": f"https://example.com/{index}",
                "title": f"Page {index}",
                "tab": 0,
                "ok": not failed,
                "error": "timeout" if failed else None,
                "notice": None,
                "at": format_time(now()),
                "duration_ms": 120 + index,
            }
            found.append(org.seal(device, "browser.action", body, task=task, session=session))
        return found

    @staticmethod
    def listed_issues(org: Org, device: Actor, task: str, session: str, events: list[Json]) -> str:
        """One more operation, that answered with a full page of issues: the list page of its result."""
        operation = str(uuid7())
        issues = [
            {
                "number": n,
                "title": f"Issue {n} of the volume repository",
                "state": "open",
                "author": f"author-{n % 7}",
                "labels": [f"label-{n % 5}"],
                "comments": n % 9,
                "created_at": format_time(now()),
                "updated_at": format_time(now()),
                "url": f"https://github.com/volume-org/repository-00000/issues/{n}",
            }
            for n in range(ISSUES, 0, -1)
        ]
        asked = {"repo": "volume-org/repository-00000", "per_page": ISSUES}
        answer = {"issues": issues, "page": 1, "per_page": ISSUES, "next_page": 2}
        bodies = (
            ("operation.params", {"operation_id": operation, "type": "github.list_issues", "params": asked}),
            ("operation.result", {"operation_id": operation, "status": "succeeded", "result": answer}),
        )
        events.extend(org.seal(device, kind, body, task=task, session=session, ref=operation) for kind, body in bodies)
        return operation

    @staticmethod
    def grouped_files(index: int, per_kind: int) -> list[Json]:
        """The file changes right after the one of round `index`, which form a file group with it: one in every tenth
        round, and `GROUPED_FILES` in the newest one of `per_kind`. So the first window of the chat (about ten rounds)
        holds a group whatever the number of kinds per round, and its newest group has more files than a group lists
        (ten): its "Show all" leads to `/o/:org/t/:task/sessions/:session/files`."""
        newest = index == per_kind - 1
        paths = [f"repo/group{index}.txt"] if newest or index % 10 == 0 else []
        paths += [f"repo/group{index}/file{number}.txt" for number in range(1, GROUPED_FILES)] if newest else []
        return [{"path": path, "op": "edit", "sha256": "1" * 64, "size": 4} for path in paths]

    @staticmethod
    def round_events(org: Org, device: Actor, task: str, kinds: Sequence[tuple[str, object, str, str]]) -> list[Json]:
        """The sealed device events `(kind, body, session, ref)` of one chat round, in order. The file changes of a run
        carry one time: the chat orders by time, then by storage order, and the round's prompt - sealed before the
        round, stored after it - shares its millisecond with the round's first events; with the millisecond ticking
        between two files it sorted between them and split the file group (one seed in about ten)."""
        found = []
        run: datetime | None = None
        for kind, body, on, ref in kinds:
            header = {"task": task, "session": on, **({"ref": ref} if ref else {})}
            run = (run or now()) if kind == "session.file" else None
            found.append(org.seal(device, kind, body, at=run, **header))
        return found

    def accepts_workvm(self, org: Org, task: str, session: str) -> bool:
        """Whether the hub stores `workvm.*` events of the session's device (it refused them while its E7 check did not
        name these kinds); the views of these items are then reported as not seedable instead of failing the seed."""
        assert self.device is not None
        body = {"workvm_id": "wvm-0000beef", "state": "created", "scope": "task", "size": "standard", "cpus": 4,
                "memory_mib": 8192, "disk_gib": 50, "implicit": True, "reason": None, "started_at": format_time(now()),
                "ended_at": None, "runtime_ms": 0}  # fmt: skip
        try:
            self.store(self.device, [org.seal(self.device, "workvm.state", body, task=task, session=session)])
        except HubError as error:
            ids = (
                "chat:workvm.run",
                "chat:workvm.state",
                "chat:test.run",
                "chat:browser.state",
                "list:browser.record",
                "chat:mac.state",
                "tab:ci",
                "route:/o/:org/t/:task/ci",
                "list:task.ci",
                "route:/o/:org/t/:task/ci/checks",
                "list:task.ci.checks",
            )
            self.unseedable.update(
                dict.fromkeys(ids, (f"the hub refuses workvm.* events of the session's device ({error.code})"))
            )
            return False
        return True

    def operation_rows(
        self, org: Org, task: str, session: str, operations: Sequence[tuple[str, int]], types: dict[str, str]
    ) -> None:
        """The operation rows (content-free) of the stored `operation.params`/`operation.result` events; `types` names
        the type of an operation that is no `github.list_repositories`."""
        assert self.device is not None
        params: dict[str, str] = {}
        results: dict[str, str] = {}
        with self.pool.connection() as connection:
            for row in connection.execute(
                "SELECT id, kind, ref FROM hub.event WHERE task_id = %s AND kind IN ('operation.params',"
                " 'operation.result')",
                (task,),
            ):
                (params if row[1] == "operation.params" else results)[str(row[2])] = str(row[0])
        at = now()
        rows = [
            (
                op,
                org.id,
                org.wg,
                task,
                session,
                self.device.id,
                self.device.id,
                types.get(op, "github.list_repositories"),
                params.get(op),
                results.get(op),
                at - timedelta(seconds=len(operations) - index),
            )
            for op, index in operations
        ]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " params_event_id, result_event_id, created_at, decided_at, started_at, finished_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s, %s, %s, %s)",
                [(*row, row[-1], row[-1], row[-1]) for row in rows],
            )
            cursor.executemany(
                "INSERT INTO hub.operation_transition (operation_id, seq, state, error_code, at, by_id)"
                " VALUES (%s, %s, %s, NULL, %s, %s)",
                [
                    (row[0], seq, state, row[-1], self.device.id)
                    for row in rows
                    for seq, state in enumerate(("received", "accepted", "executing", "succeeded"), start=1)
                ],
            )

    def charges(self, org: Org, task: str, sessions: Sequence[str], count: int) -> None:
        """`count` charges of the task's sessions (rows without content, as the billing outbox stores them)."""
        assert self.device is not None
        start = now() - timedelta(days=2)
        rows = [
            (str(uuid7()), org.id, org.wg, task, sessions[index % len(sessions)], self.device.id, 1_000_000 + index,
             "tokens" if index % 2 else "runtime", start + timedelta(seconds=index), 1234, 1,
             Jsonb({"input_tokens": 100, "output_tokens": 20} if index % 2 else {"seconds": 60}))
            for index in range(count)
        ]  # fmt: skip
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
                " amount_micro_usd, price_version, quantity) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )

    def accounts(self, founder: Actor, org: Org, people: Sequence[str], counts: Mapping[str, int]) -> None:
        """What the accounts of the organization list: the use of the subscriptions, the billing and the founder's
        passkeys."""
        self.value_usage(org, people, counts)
        self.billing(org, people[: counts["value_people"]], counts["credits"])
        self.passkeys(founder.id, counts["founder_passkeys"])

    def billing(self, org: Org, people: Sequence[str], credits: int) -> None:
        """The usage of the last 30 UTC days per day and workgroup and per person, and `credits` credit entries with
        the account they add up to (rows without content, as the billing stores them). No price list: one in force
        switches the billing of the whole hub on (`NEVER_SEEDED`)."""
        assert self.device is not None
        today = now().date()
        days = [today - timedelta(days=back) for back in range(30)]
        per_person = [
            (org.id, day, person, kind, 1_000 * (1 + (index * 7 + day.day) % 90), 600 * (1 + index))
            for day in days
            for index, person in enumerate(people)
            for kind in ("tokens", "runtime")
        ]
        per_day = [
            (
                org.id,
                day,
                org.wg,
                self.device.id,
                kind,
                sum(row[4] for row in per_person if row[1] == day and row[3] == kind),
                sum(row[5] for row in per_person if row[1] == day and row[3] == kind),
            )
            for day in days
            for kind in ("tokens", "runtime")
        ]
        start, amount = now() - timedelta(days=credits), 10_000_000
        entries = [
            (org.id, n, start + timedelta(days=n - 1), "start" if n == 1 else "grant", amount, amount * n,
             None if n == 1 else f"Credit {n}", "hub" if n == 1 else "operator")
            for n in range(1, credits + 1)
        ]  # fmt: skip
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                per_person,
            )
            cursor.executemany(
                "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                per_day,
            )
            cursor.executemany(
                "INSERT INTO hub.credit_entry (org_id, n, at, kind, amount_micro_usd, balance_micro_usd, reason, actor)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                entries,
            )
            cursor.execute(
                "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd, updated_at)"
                " VALUES (%s, %s, %s, %s)",
                (org.id, amount * credits, amount * credits, now()),
            )

    def shared_subscriptions(self, org: Org, members: Sequence[Actor], count: int) -> list[str]:
        """`count` further subscriptions of the members, each released for the organization (rows without content: the
        list "All subscriptions" names them by their ID and opens none), so the founder's page lists them all - far
        more than one window of `subscriptions.all` (ADR-788 section 2 l). Their IDs, oldest first."""
        at = now()
        records = [(str(uuid7()), members[index % len(members)].id) for index in range(count)]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary, address_epoch, address)"
                " VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, %s, %s, false, 1, repeat('A', 496))",
                [
                    (record, owner, secrets.token_bytes(32), secrets.token_bytes(64), at, at)
                    for record, owner in records
                ],
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                [(record, owner, Jsonb([org.id]), at) for record, owner in records],
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_address"
                " (record_id, org_id, epoch, sealed, reason, author_id, written_at, record_version)"
                " VALUES (%s, %s, 1, repeat('A', 496), 'written', %s, %s, 1)",
                [(record, org.id, owner, at) for record, owner in records],
            )
            cursor.executemany(NO_READING, records)
        return [record for record, _owner in records]

    def value(
        self,
        org: Org,
        tasks: Sequence[str],
        people: Sequence[str],
        subscriptions: Sequence[str],
        counts: Mapping[str, int],
    ) -> None:
        """The token consumption of the AI value overview (ADR-1164; rows without content, as the outbox stores them):

        - the first `value_tasks` of `tasks` get one stopped session each with `value_hours` token hours of
          `hub.cost_hour` (`source` `tokens`, the models of `VALUE_MODELS` in turn) in the last `VALUE_SPAN_HOURS`;
        - the responsible person (`agent_hub.costs.attribution.responsible`): of every task but each
          `value_people + 1`-th the next of the first `value_people` of `people` as its assignee, else the founder;
        - the first `value_subscriptions` of `subscriptions` (counted by their use mirror) were created every three days
          from 40 days ago on and get the tiers of `VALUE_TIERS` in turn, assigned by the founder; every tier of
          `VALUE_PRICES` has a price from before the 30 days and a newer one inside them."""
        device = self.device.id if self.device is not None else None
        founder = org.founder.id
        top = now().replace(minute=0, second=0, microsecond=0)
        chosen = list(people[: counts["value_people"]])
        sessions: list[tuple[object, ...]] = []
        transitions: list[tuple[object, ...]] = []
        hours: list[tuple[object, ...]] = []
        assignees: list[tuple[str, str]] = []
        for index, task in enumerate(tasks[: counts["value_tasks"]]):
            session = str(uuid7())
            spots = sorted(
                {
                    top - timedelta(hours=1 + (index * 37 + step * 97) % VALUE_SPAN_HOURS)
                    for step in range(counts["value_hours"])
                }
            )
            started, ended = spots[0], spots[-1] + timedelta(minutes=50)
            main_model = VALUE_MODELS[index % len(VALUE_MODELS)][0]
            sessions.append((session, task, org.id, org.wg, founder, device, main_model, started, ended))
            transitions.append((session, 1, "working", started, device))
            transitions.append((session, 2, "stopped", ended, device))
            for step, hour in enumerate(spots):
                model, rate = VALUE_MODELS[(index + step) % len(VALUE_MODELS)]
                if index % 50 == 0 and step == 0:
                    model = ""
                quantity = 20_000 + (index * 7_919 + step * 104_729) % 480_000
                hours.append((hour, session, task, org.id, org.wg, model, quantity, quantity * rate))
            turn = index % (len(chosen) + 1)
            if turn:
                assignees.append((task, chosen[turn - 1]))
        counted = list(subscriptions[: counts["value_subscriptions"]])
        at = now()
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, model_access,"
                " model_id, created_at, ready_at, first_working_at, ended_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 0, 'stopped', 'subscription', %s, %s, %s, %s, %s)",
                [(*row[:-2], row[-2], row[-2], row[-2], row[-1]) for row in sessions],
            )
            cursor.executemany(
                "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
                " VALUES (%s, %s, %s, NULL, %s, %s, %s)",
                [(*row[:4], row[3], row[4]) for row in transitions],
            )
            cursor.executemany(
                "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, quantity,"
                " value_micro_usd) VALUES (%s, %s, %s, %s, %s, 'tokens', %s, %s, %s)",
                hours,
            )
            cursor.executemany("UPDATE hub.task SET assignee_id = %s WHERE id = %s", [(a, t) for t, a in assignees])
            created = [(at - timedelta(days=40 - 3 * number), sub) for number, sub in enumerate(counted)]
            cursor.executemany(
                "UPDATE hub.credential SET created_at = %s, updated_at = %s WHERE id = %s",
                [(moment, moment, sub) for moment, sub in created],
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_tier_price (org_id, tier, valid_from, monthly_price_micro_usd, set_by)"
                " VALUES (%s, %s, %s, %s, %s)",
                [
                    (org.id, tier, at - timedelta(days=days), price, founder)
                    for tier, before, inside in VALUE_PRICES
                    for days, price in ((45, before), (10, inside))
                ],
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
                " VALUES (%s, %s, %s, %s, %s)",
                [
                    (org.id, sub, at, VALUE_TIERS[number % len(VALUE_TIERS)], founder)
                    for number, sub in enumerate(counted)
                ],
            )

    def value_usage(self, org: Org, people: Sequence[str], counts: Mapping[str, int]) -> list[str]:
        """The usage rows of the AI value overview (ADR-1164; rows without content, as the outbox stores them): a
        primary record of the first of `people` and `value_served` records of the next ones without a use mirror,
        created 100 days ago, are counted only because they served the organization. The first of these is the primary
        `openai_subscription` record of its owner, with the tier `VALUE_PROGRAM_TIER`; the others are further
        `claude_subscription` records without a tier. They carry `value_usage_sessions` sessions of the volume org in
        every five-minute slot of the last `value_usage_days` days (`VALUE_USAGE`), and the first two records
        `value_usage_foreign` sessions of another organization. The shared subscriptions get no row, so the pages of
        "Who used how much" keep their data. The records, those two first."""
        at = now()
        created = at - timedelta(days=100)
        owners = [people[index % len(people)] for index in range(counts["value_served"] + 1)]
        records = [str(uuid7()) for _ in owners]
        top = at.replace(minute=at.minute - at.minute % 5, second=0, microsecond=0) - timedelta(minutes=5)
        slots = counts["value_usage_days"] * SLOTS_PER_DAY
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " created_at, is_primary, address_epoch, address)"
                " VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, %s, 1, repeat('A', 496))",
                [
                    (
                        record,
                        owner,
                        "openai_subscription" if index == 1 else "claude_subscription",
                        secrets.token_bytes(32),
                        secrets.token_bytes(64),
                        created,
                        created,
                        index <= 1,
                    )
                    for index, (record, owner) in enumerate(zip(records, owners, strict=True))
                ],
            )
            cursor.executemany(NO_READING, list(zip(records, owners, strict=True)))
            cursor.executemany(
                "INSERT INTO hub.subscription_address"
                " (record_id, org_id, epoch, sealed, reason, author_id, written_at, record_version)"
                " VALUES (%s, %s, 1, repeat('A', 496), 'written', %s, %s, 1)",
                [(record, org.id, owner, created) for record, owner in zip(records, owners, strict=True)],
            )
            cursor.execute(
                "INSERT INTO hub.subscription_tier_assignment (org_id, credential_id, set_at, tier, set_by)"
                " VALUES (%s, %s, %s, %s, %s)",
                (org.id, records[1], at, VALUE_PROGRAM_TIER, org.founder.id),
            )
            for place, (target, sessions, chosen) in enumerate(
                (
                    (org.id, counts["value_usage_sessions"], records),
                    (str(uuid7()), counts["value_usage_foreign"], records[:2]),
                )
            ):
                cursor.execute(
                    VALUE_USAGE,
                    {
                        "org": target,
                        "prefix": secrets.token_hex(7) + f"{place:02x}",
                        "session_slots": SESSION_SLOTS,
                        "top": top,
                        "slots": slots,
                        "sessions": sessions,
                        "ids": chosen,
                        "owners": owners[: len(chosen)],
                    },
                )
        return records

    def task_of(self, session: str) -> str:
        with self.pool.connection() as connection:
            row = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session,)).fetchone()
        assert row is not None
        return str(row[0])

    def subagents(self, org: Org, task: str, main: str, depth: int, siblings: int) -> str:
        """A chain of subagents deeper than the hub's limit (2) and more siblings than it allows (10)."""
        parent = main
        for level in range(1, depth + 1):
            parent = self.session(org, task, parent, level)
        for _ in range(siblings):
            self.session(org, task, main, 1)
        return parent

    def whiteboards(self, founder: Actor, org: Org, task: str, entries: int, versions: int) -> Json:
        """`entries` entries on every level and `versions` versions of one workgroup entry (64 KiB each)."""
        events: list[Json] = []
        org_events: list[Json] = []
        for level in ("org", "workgroup", "task"):
            for index in range(entries):
                ref = str(uuid7())
                text = f"# Note {index} on the {level} level\n\n" + "Some *Markdown* text of the note. " * 20
                body = {"level": level, "text": text}
                if level == "org":
                    org_events.append(org.seal(founder, "whiteboard.entry", body, scope="org", ref=ref))
                else:
                    extra = {"task": task} if level == "task" else {}
                    events.append(org.seal(founder, "whiteboard.entry", body, at=None, ref=ref, **extra))
        history = str(uuid7())
        base = org.seal(founder, "whiteboard.entry", {"level": "workgroup", "text": self.version_text(0)}, ref=history)
        self.store(founder, org_events)
        self.store(founder, [*events, base])
        previous = str(base["header"]["id"])
        edits = []
        for version in range(1, versions):
            edit = org.seal(
                founder, "whiteboard.edit", {"text": self.version_text(version), "base_event_id": previous}, ref=history
            )
            previous = str(edit["header"]["id"])
            edits.append(edit)
        self.store(founder, edits)
        return {"history": history}

    def topics(self, founder: Actor, org: Org, count: int) -> str:
        """`count` topics of the organization (`topic.profile`, ADR-107 section 7), every second one with a key prefix
        (`topic.key`, WM-03): more than the sidebar (eight) and the landing page of the topics (ten) show, so the
        navigation of work management (WM-18) is measured with its full list. Returns the first topic by name, the one
        the volume spec opens."""
        events: list[Json] = []
        first = ""
        for index in range(count):
            ref = str(uuid7())
            first = first or ref
            events.append(org.seal(founder, "topic.profile", {"name": f"Topic {index:03d}"}, scope="org", ref=ref))
            if index % 2 == 0:
                key = {"key": f"T{index:03d}", "former_keys": []}
                events.append(org.seal(founder, "topic.key", key, scope="org", ref=ref))
        self.store(founder, events)
        return first

    @staticmethod
    def version_text(version: int) -> str:
        """About 64 KiB of lines, a few of them changed in every version."""
        lines = [f"line {line:05d} of a long whiteboard entry" for line in range(1800)]
        for line in range(version % 7, len(lines), 97):
            lines[line] = f"line {line:05d} changed in version {version}"
        return "\n".join(lines)[:BIG]

    def pr_links(
        self,
        founder: Actor,
        org: Org,
        tasks: Sequence[str],
        count: int,
        *,
        members: Sequence[Actor] = (),
        others: tuple[int, int] = (0, 0),
    ) -> None:
        """`count` open pull requests linked by the founder (`link_by_user`, sealed bodies), 3 of 4 to the big task, and
        after them `others` to the small task: so many of unknown state, in turn for each of its four reasons, and so
        many ended ones, in turn merged and closed. The hub holds what makes them so in its own row of the pull request
        a member named (`hub.pr_link_pull`, written directly: the lane reads no GitHub), and none for the reason
        `not_tied`; the hub's jobs read and settle links of closed tasks only, so the rows stay as they are, and the job
        `contexts.link_states` stores the states and figures from them.

        The links of each kind are one second apart in their order. The older half starts `OLD_LINKS_BACK` (3 days) back
        and the younger half `YOUNG_LINKS_BACK` (2 hours) back, so the first half is older than 24 hours and the second
        half is not, with hours to spare on both sides for the whole time a cached data set is used: the pages of the
        old ones per responsible person (PR-STALE-BY-PERSON) have rows and the figure "Older than 24 h" is exactly half
        the open ones. Every second old open link has a person of its own set by hand, in turn one of the first
        `STALE_PERSONS` members (the task's person the others), so the breakdown names more than ten persons and its
        "Show all {n}" leads to the sub-page."""
        key = org.keys[("wg", org.wg, 1)]
        link_key, body_key = context_format.pr_link_key(key), context_format.pr_link_body_key(key)
        at, half = now(), count // 2
        kinds = [(LINKS_OPEN, count), (LINKS_UNKNOWN, others[0]), (LINKS_ENDED, others[1])]
        links = [(held[place % len(held)], place, size) for held, size in kinds for place in range(size)]
        with self.pool.connection() as connection, connection.transaction():
            for index, (held, place, size) in enumerate(links):
                made = at - (OLD_LINKS_BACK if place < size // 2 else YOUNG_LINKS_BACK) + timedelta(seconds=place)
                repo, number = f"volume-org/repository-{index % 20:02d}", index + 1
                task = tasks[0] if index % 4 and index < count else tasks[1]
                tag = context_format.pr_link_tag(link_key, repo, number)
                sealed = context_format.seal_pr_link(
                    body_key, wg_id=org.wg, epoch=1, tag=tag, task_id=task, origin=f"user:{founder.id}", repo=repo,
                    number=number,
                )  # fmt: skip
                context_store.link_by_user(
                    connection, UUID(founder.id), UUID(org.wg), epoch=1, tag=tag, sealed=sealed, task_id=task,
                    now=made,
                )  # fmt: skip
                if held is not None:
                    state, error = held
                    read = None if state is None else made
                    connection.execute(
                        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by,"
                        " named_at, state, github_at, read_at, read_error)"
                        " VALUES (%s, 1, %s, %s, %s, %s, 'member', %s, %s, %s, %s, %s, %s)",
                        (org.wg, tag, org.id, repo, number, founder.id, made, state, read, read, error),
                    )
                if members and index < half and index % 2:
                    person = members[(index // 2) % min(STALE_PERSONS, len(members))]
                    connection.execute(
                        "UPDATE hub.pr_link SET assignee_id = %s WHERE wg_id = %s AND epoch = 1 AND tag = %s",
                        (person.id, org.wg, tag),
                    )

    def links_and_changes(self, founder: Actor, org: Org, tasks: Sequence[str], counts: dict[str, int]) -> None:
        """The links of the big task (`task_links`) and the changes of its history (`task_changes`)."""
        self.task_links(founder, org, tasks, counts["task_links"])
        self.task_changes(founder, org, tasks[0], counts["task_changes"])

    def task_changes(self, founder: Actor, org: Org, task: str, count: int) -> None:
        """`count` changes of the urgency of `task` by the founder, a second apart up to now: the audit rows the hub
        writes for a change of the fields (`agent_hub.sessions.taskstate.audit`), in turn to "high" and back to
        "normal". An even `count` ends with the urgency the task has."""
        first = now() - timedelta(seconds=count)
        actor = taskstate.Actor("user", UUID(founder.id))
        row = taskstate.TaskRow(UUID(task), UUID(org.id), UUID(org.wg), UUID(founder.id), "working", None)
        with self.pool.connection() as connection, connection.transaction(), audit_chain.held(connection):
            for index in range(count):
                detail = {"urgency": "normal" if index % 2 else "high"}
                at = first + timedelta(seconds=index)
                taskstate.audit(connection, actor, "task.fields", row, at, detail=detail)

    def task_links(self, founder: Actor, org: Org, tasks: Sequence[str], count: int) -> None:
        """`count` links of the big task (ADR-455 section 4; the hub's bound is 1 000 per task), "relates to" the next
        tasks, made by the founder: rows without content, inserted directly like the tasks themselves."""
        start = now() - timedelta(days=1)
        others = tasks[1 : 1 + count]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
                " VALUES (%s, %s, %s, %s, 'relates', %s, %s)",
                [
                    (str(uuid7()), org.id, tasks[0], other, founder.id, start + timedelta(seconds=index))
                    for index, other in enumerate(others)
                ],
            )

    def log_queries(self, founder: Actor, org: Org, task: str, session: str, count: int) -> None:
        """The workgroup released for production logs and `count` log queries of the big session in its record
        (ADR-775 section 3; the list `wg-settings.logs` pages past its page and window): rows without a log line,
        inserted directly like the tasks themselves."""
        start = now() - timedelta(days=1)
        device = self.device.id if self.device else founder.id
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO hub.logs_release (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, true, %s, %s)",
                (org.wg, org.id, founder.id, start),
            )
            cursor.executemany(
                "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id,"
                " triggered_by, device_id, logql, range_start, range_end, row_limit, direction, outcome, entries,"
                " started_at, finished_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 100, 'backward',"
                " 'ok', %s, %s, %s)",
                [
                    (
                        str(uuid7()), org.id, org.wg, task, session, founder.id, founder.id, device,
                        f'{{app="api"}} |= "error {index}"', at - timedelta(hours=1), at, index % 100, at,
                        at + timedelta(seconds=1),
                    )
                    for index, at in ((index, start + timedelta(seconds=index)) for index in range(count))
                ],
            )  # fmt: skip

    def monitors(self, org: Org, tasks: Sequence[str], count: int) -> None:
        """Monitor records of `count` tasks after the big and the small one (ADR-940 section 9; the page "Monitors"
        lists at most 100): rows without content, inserted directly like the tasks themselves. The mode is not on for
        them, so the hub shows them `off`; the page lists every record the user may read."""
        start = now() - timedelta(days=1)
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour,"
                " daily_cost_cap_micro_usd, last_started_at, last_ok_at, state_at, created_at, updated_at)"
                " VALUES (%s, %s, %s, 'running', 180, 6, 10000000, %s, %s, %s, %s, %s)",
                [
                    (task, org.id, org.wg, at, at, start, start, at)
                    for task, at in (
                        (task, start + timedelta(minutes=index)) for index, task in enumerate(tasks[2 : 2 + count])
                    )
                ],
            )

    def deploy(self, founder: Actor, org: Org, count: int, retired: int = 0) -> Json:
        """A deploy target of the volume workgroup with one open request (ADR-849 sections 3 and 4; the approval page
        `/deploy/:target/:request`): the target's record sealed under the workgroup key by the founder and stored
        through the hub's `targets.create`; the device's proposal and status signed as `ssh-keygen -Y sign` signs them
        and `count` signatures of two Ed25519 keys over the request, every entry sealed as section 3.4 says and stored
        through the hub's `entries.append` with every check. The request is valid for 23 hours from the seed. Before
        it `retired` targets that were created and retired, for their list (`retired_targets`)."""
        self.retired_targets(founder, org, retired)
        at = now().replace(microsecond=0)
        box = self.deploy_box(
            founder, org, at, label="Volume target", repository="volume-org/service", gate_target="host-a/api/service"
        )
        not_after = (at + timedelta(hours=23)).strftime(SECOND)
        text = (
            "dfx-deploy-approval-v1\nrepository volume-org/service\nenvironment prd\nbranch main\n"
            "target host-a/api/service\n"
            f"commit {'1' * 40}\nbase {'2' * 40}\nrollback no\nartifact source\n"
            f"issued {at.strftime(SECOND)}\nnot-after {not_after}\n"
            f"nonce {secrets.token_hex(16)}\n"
        )
        request = deploy_mailbox.request_id(text)
        box.propose(text, not_after)
        approvers = [Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()]
        for index in range(count):
            sig = deploy_sshsig.sign_ed25519(approvers[index % 2], text.encode("ascii"), deploy_sshsig.NS_PRD)
            meta = {"fingerprint": deploy_sshsig.key_fingerprint_of(sig), "request": request}
            box.store("signature", meta, {"sig": sig, "v": 1}, box.both, UUID(founder.id))
        box.report(
            f"dfx-deploy-status-v1\ntarget host-a/api/service\ntime {now().strftime(SECOND)}\n"
            f"deployed {'2' * 40}\nrequest none\nrejected {request} host-a/api/service {'1' * 40}: 0 of 2 keys [-]"
            " (no other signature)\n"
        )
        return {"deploy_target": box.id, "deploy_request": request}

    def deploy_box(
        self, founder: Actor, org: Org, at: datetime, *, label: str, repository: str, gate_target: str
    ) -> DeployBox:
        """A live deploy target of the volume workgroup: its record sealed under the workgroup key by the founder and
        stored through the hub's `targets.create`."""
        device_sig = Ed25519PrivateKey.generate()
        device_kem = X25519PrivateKey.generate()
        reader = X25519PrivateKey.generate()
        target = str(uuid7())
        body: Json = {
            "branch": "main",
            "environment": "prd",
            "label": label,
            "reader_sk": b64u_encode(x25519_private_raw(reader)),
            "repository": repository,
            "target": gate_target,
        }
        if (repository, gate_target) == (release_text.REPOSITORY, release_text.TARGET):
            body["release"] = True  # the mark by which the page finds the target of the one-step release
        header = deploy_record.new_header(id=target, wg=org.wg, epoch=1, author=founder.id, ts=format_time(at))
        record = deploy_record.seal_target(org.keys["wg", org.wg, 1], header, body_json(body), founder.identity.sig)
        new = deploy_targets.NewTarget(
            record=record,
            device_sig=deploy_sshsig.ed25519_key_line(ed25519_public_raw(device_sig)),
            device_kem=b64u_encode(x25519_public_raw(device_kem)),
            reader_kem=b64u_encode(x25519_public_raw(reader)),
            ask=[UUID(founder.id)],
        )
        author = credential_records.Author(UUID(founder.id), "user", founder.identity.sig_public())
        with self.pool.connection() as connection, connection.transaction():
            deploy_targets.create(connection, wg=UUID(org.wg), new=new, author=author, user=UUID(founder.id), now=at)
        recipients = {"reader": x25519_public_raw(reader)}
        both = {**recipients, "device": x25519_public_raw(device_kem)}
        return DeployBox(target, device_sig, recipients, both, cast(HubContext, _DeployContext(self.pool)))

    def release_grant(self, connection: Connection, org: Org, person: str) -> str:
        """A live release grant of the volume workgroup (ADR-1821 section 4), set by the founder."""
        grant = str(uuid7())
        connection.execute(
            "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at)"
            " VALUES (%s, %s, %s, %s, 'dfxswiss/agent', 'main', true, %s, %s)",
            (grant, org.id, org.wg, person, org.founder.id, now()),
        )
        return grant

    def rollout(self, founder: Actor, org: Org, pulls: int, devices: int) -> Json:
        """The release of the open release pull request `staging` -> `main` of `core_pulls` (ADR-1821): a deploy target
        `agent-core/agent-hub` of its own, whose device proposed the release text (13 lines, valid for 23 hours) and
        reported every step of its rollout to `devices` devices in its signed status; the request itself as the hub
        keeps it once the founder's approval ordered the merge, and that merge - rows without content. The hub names
        the target's steps only while its trusted configuration binds that target, which the spec writes with the line
        of the device's key (`web/e2e/volume/github-pull.spec.ts`)."""
        at = now().replace(microsecond=0)
        box = self.deploy_box(
            founder,
            org,
            at,
            label="Volume release target",
            repository=release_text.REPOSITORY,
            gate_target=release_text.TARGET,
        )
        number, not_after = pulls + 2, (at + timedelta(hours=23)).strftime(SECOND)
        fields = {
            **release_text.FIXED,
            "pull": str(number),
            "base": RELEASE_BASE,
            "head": RELEASE_HEAD,
            "tree": "e" * 40,
            "issued": at.strftime(SECOND),
            "not-after": not_after,
            "nonce": secrets.token_hex(16),
        }
        lines = [release_text.FIRST_LINE, *(f"{name} {fields[name]}" for name in release_text.ORDER)]
        found = release_text.parse("\n".join(lines) + "\n")
        seq, sig = box.propose(found.text, not_after)
        release, merge = str(uuid7()), str(uuid7())
        # as `ssh-keygen -l` names a key; no approval key of the founder is registered
        fingerprint = deploy_sshsig.fingerprint(secrets.token_bytes(32))
        with self.pool.connection() as connection, connection.transaction():
            grant = self.release_grant(connection, org, founder.id)
            connection.execute(
                "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id,"
                " origin, grant_id, idempotency_key, state, merge_sha, created_at, updated_at, ended_at) VALUES (%s,"
                " %s, %s, 'dfxswiss/agent', %s, 'main', %s, 'user', %s, 'release', %s, 'volume-release-1', 'merged',"
                " %s, %s, %s, %s)",
                (merge, org.id, org.wg, number, found.head, founder.id, grant, RELEASE_MERGE, at, at, at),
            )
            connection.execute(
                "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq,"
                " text, proposal_sig, issued, not_after, state, merge_request_id, created_by, created_at, updated_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'ordered', %s, %s, %s, %s)",
                (
                    *(release, found.request_id, org.id, org.wg, number, found.base, found.head, found.tree, box.id),
                    *(seq, found.text, sig, found.issued, found.not_after, merge, founder.id, at, at),
                ),
            )
            connection.execute(
                "INSERT INTO hub.release_approval (id, release_id, org_id, wg_id, person_id, credential_id,"
                " fingerprint, signature, at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'volume', %s)",
                (str(uuid7()), release, org.id, org.wg, founder.id, secrets.token_bytes(16), fingerprint, at),
            )
        names = [f"runner-{index + 1}" for index in range(devices)]
        steps: list[tuple[str, str | None]] = [("pause", None), ("backup", None), ("hub", None)]
        steps += [("device" if index else "canary", name) for index, name in enumerate(names)]
        steps += [("executor", None), *(("reopen", name) for name in names), ("done", None)]
        records = [
            json.dumps(
                {
                    "cause": None,
                    "device": device,
                    "ended": format_time(at + timedelta(seconds=index + 1)),
                    "n": index + 1,
                    "request": found.request_id,
                    "started": format_time(at + timedelta(seconds=index)),
                    "state": "done",
                    "step": step,
                    "v": 1,
                },
                separators=(",", ":"),
            )
            for index, (step, device) in enumerate(steps)
        ]
        reported = (at + timedelta(seconds=len(steps))).strftime(SECOND)
        head = f"dfx-deploy-status-v1\ntarget {release_text.TARGET}\ntime {reported}\n"
        head += f"deployed {RELEASE_MERGE}\nrequest {found.request_id}\n"
        box.report(head + "\n".join(records) + "\n")
        return {"release_target": box.id, "release_device": box.device_line()}

    def retired_targets(self, founder: Actor, org: Org, count: int) -> None:
        """`count` deploy targets of the volume workgroup, created and retired through the hub (ADR-849 section 4), each
        with a record sealed under the workgroup key and keys of its own."""
        author = credential_records.Author(UUID(founder.id), "user", founder.identity.sig_public())
        for index in range(count):
            target, at = str(uuid7()), now().replace(microsecond=0)
            reader = X25519PrivateKey.generate()
            body = {
                "branch": "main",
                "environment": "prd",
                "label": f"Retired target {index}",
                "reader_sk": b64u_encode(x25519_private_raw(reader)),
                "repository": "volume-org/service",
                "target": f"host-{index}/api/service",
            }
            header = deploy_record.new_header(id=target, wg=org.wg, epoch=1, author=founder.id, ts=format_time(at))
            new = deploy_targets.NewTarget(
                record=deploy_record.seal_target(
                    org.keys["wg", org.wg, 1], header, body_json(body), founder.identity.sig
                ),
                device_sig=deploy_sshsig.ed25519_key_line(ed25519_public_raw(Ed25519PrivateKey.generate())),
                device_kem=b64u_encode(x25519_public_raw(X25519PrivateKey.generate())),
                reader_kem=b64u_encode(x25519_public_raw(reader)),
                ask=[UUID(founder.id)],
            )
            with self.pool.connection() as connection, connection.transaction():
                deploy_targets.create(
                    connection, wg=UUID(org.wg), new=new, author=author, user=UUID(founder.id), now=at
                )
                deploy_targets.retire(connection, target_id=UUID(target), author=author, user=UUID(founder.id), now=at)

    def work_management(
        self, founder: Actor, org: Org, tasks: Sequence[str], people: Sequence[str], counts: dict[str, int]
    ) -> str:
        """The data of work management: the children of the big task (WM-08), its watchers and work logs (WM-17), the
        topics of the organization (WM-18), the timeline of the first topic (WM-22), the organization's own issue
        types and resolutions (WM-19a) and the list of types of the first topic (WM-19b). Returns the first topic by
        name (`topics`)."""
        self.children(tasks[0], tasks[100 : 100 + counts["children"]])
        self.watchers(org, tasks[0], people[: counts["watchers"]], counts)
        self.work_config(founder, org, counts["issue_types"], counts["resolutions"])
        topic = self.topics(founder, org, counts["topics"])
        # tasks no other part of the data set uses (the AI value's are the first 1 200 after the live sessions)
        self.timeline(org, founder.id, topic, tasks[2_000 : 2_000 + counts["timeline_epics"]], counts["timeline_links"])
        self.topic_types(org, topic)
        self.custom_fields(founder, org, tasks[1], topic)
        return topic

    def custom_fields(self, founder: Actor, org: Org, task: str, topic: str) -> None:
        """The most custom fields a topic has (`topic.fields`, ADR-455 section 2) and a value of each at `task`
        (`task.fields`): the task page shows ten of them, their list page every one. The task itself stays without a
        topic, so they are its values of another topic. With them the most labels a task carries (`label.profile`,
        section 3), shown the same way."""
        fields = [{"id": str(uuid7()), "name": f"Field {index:02d}", "type": "text"} for index in range(FIELDS)]
        self.store(founder, [org.seal(founder, "topic.fields", {"fields": fields}, scope="org", ref=topic)])
        values = {field["id"]: f"Value of {field['name']}" for field in fields}
        labels = [str(uuid7()) for _ in range(LABELS)]
        profiles = [
            org.seal(founder, "label.profile", {"name": f"Label {index:02d}"}, scope="org", ref=label)
            for index, label in enumerate(labels)
        ]
        self.store(founder, profiles)
        self.store(founder, [org.seal(founder, "task.fields", {"values": values, "labels": labels}, task=task)])

    def rules_and_todos(
        self, founder: Actor, org: Org, topic: str, tasks: Sequence[str], counts: dict[str, int]
    ) -> str:
        """The automation rules (`automation`) and the to-dos of the second task (`todos`), in this order; returns the
        newest rule."""
        rule = self.automation(founder, org, topic, tasks, counts)
        self.todos(founder, org, tasks[1], counts["todos"])
        return rule

    def automation(self, founder: Actor, org: Org, topic: str, tasks: Sequence[str], counts: dict[str, int]) -> str:
        """The automation rules of the organization (work management, WM-15a; `rules`, `rules_live` and `rule_runs` of
        `COUNTS`): the stored bound (2 000) with the live bound (200) not archived - every fourth live one switched off,
        every tenth of the first topic -, each live one named by its sealed `rule.profile`, so the landing pages show
        ten of many and the full lists read the archived ones page by page; and `rule_runs` runs of the newest rule on
        the tasks of the organization's workgroup in every outcome, more than the rule's page shows (ten) and than one
        page of its full list, the first half of them on the big task with an open offer of its newest run (WM-15b: the
        task page shows five runs and the offer, the task's full list reads more than one page of 200). Rows inserted
        directly like the tasks themselves. Returns the newest rule."""
        start = now() - timedelta(days=2)
        live = counts["rules_live"]
        rules = [str(uuid7()) for _ in range(counts["rules"])]
        newest = rules[-1]
        actions = Jsonb([{"kind": "status", "status": "completed"}])
        rows = []
        for index, ref in enumerate(rules):
            # the newest IDs are the live ones: the list reads newest first
            alive = index >= len(rules) - live
            state = ("disabled" if index % 4 == 1 else "enabled") if alive else "archived"
            gone = None if alive else start
            on_topic = topic if alive and index % 10 == 3 else None
            rows.append(
                (
                    ref,
                    org.id,
                    on_topic,
                    Jsonb({}),
                    actions,
                    state,
                    founder.id,
                    start,
                    founder.id,
                    start,
                    founder.id if gone else None,
                    gone,
                )
            )
        outcomes = ("done", "unchanged", "not_matched", "skipped", "no_access", "failed", "depth", "loop", "throttled")
        runs = [
            (
                str(uuid7()),
                newest,
                org.id,
                org.wg,
                # the first half on the big task, more than one page of its full list (WM-15b: 200 a page)
                tasks[0] if index < counts["rule_runs"] // 2 else tasks[2 + index % 400],
                f"task:{index}",
                str(uuid7()),
                index % 3,
                outcomes[index % len(outcomes)],
                founder.id,
                start + timedelta(minutes=index),
            )
            for index in range(counts["rule_runs"])
        ]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.automation_rule (id, org_id, topic_id, trigger, trigger_field, condition, actions,"
                " state, version, saved_by, saved_at, created_by, created_at, archived_by, archived_at, since_seq)"
                " VALUES (%s, %s, %s, 'children_done', NULL, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, 0)",
                rows,
            )
            cursor.executemany(
                "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq,"
                " event_key, chain_id, depth, outcome, acted_as, at)"
                " VALUES (%s, %s, 1, %s, %s, %s, 'children_done', 1, %s, %s, %s, %s, %s, %s)",
                runs,
            )
            # the open offer of the newest run on the big task, to any writer (WM-15b: its task page shows it)
            offered = runs[counts["rule_runs"] // 2 - 1]
            cursor.execute(
                "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at,"
                " state) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s, 'open')",
                (str(uuid7()), newest, offered[0], org.id, org.wg, tasks[0], offered[-1]),
            )
        # the newest rule - the one whose page is measured - has the longest description the contract takes in the most
        # lines (1,000 lines of one character, 1,999 characters), so the calm guard measures its preview (ADR-796 C2)
        longest = "\n".join(str(index % 10) for index in range(1000))
        self.store(
            founder,
            [
                org.seal(
                    founder,
                    "rule.profile",
                    {"name": f"Rule {index:04d}", **({"description": longest} if ref == newest else {})},
                    scope="org",
                    ref=ref,
                )
                for index, ref in enumerate(rules)
                if index >= len(rules) - live
            ],
        )
        return newest

    def topic_types(self, org: Org, topic: str) -> None:
        """The list of types of `topic` (work management, WM-19b): the five built-in types, then every live own type of
        the organization (`work_config`: 50, the live bound), every seventh entry hidden - 55 entries, more than the
        topic's settings show (ten), so the full list of its types is measured. Rows inserted directly like the tasks
        themselves."""
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            own = [
                row[0]
                for row in cursor.execute(
                    "SELECT id FROM hub.issue_type WHERE org_id = %s AND archived_at IS NULL ORDER BY id DESC",
                    (org.id,),
                ).fetchall()
            ]
            entries = [(code, None) for code in ("epic", "story", "task", "bug", "subtask")]
            entries += [("custom", type_id) for type_id in own]
            hidden = now() - timedelta(days=1)
            cursor.executemany(
                "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position, hidden_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (str(uuid7()), topic, org.id, code, type_id, position, hidden if position % 7 == 6 else None)
                    for position, (code, type_id) in enumerate(entries)
                ],
            )

    def work_config(self, founder: Actor, org: Org, types: int, resolutions: int) -> None:
        """The organization's own issue types and resolutions (work management, WM-19a; `issue_types` and `resolutions`
        of `COUNTS`): the stored bound of each (100), the first half of the types and the first 20 resolutions live (the
        live bounds), the rest archived - more than the landing pages show (ten), so the configuration pages are
        measured with their full lists. Rows inserted directly like the tasks themselves, each named by its sealed
        profile (`type.profile`, `resolution.profile`)."""
        start = now() - timedelta(days=3)
        icons = ("feature", "improvement", "spike", "research", "incident", "risk", "question", "chore")
        type_rows = [
            (str(uuid7()), index, start + timedelta(minutes=index), None if index < types // 2 else start)
            for index in range(types)
        ]
        resolution_rows = [
            (str(uuid7()), index, start + timedelta(minutes=index), None if index < 20 else start)
            for index in range(resolutions)
        ]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.issue_type (id, org_id, level, icon, color, created_by, created_at, archived_at)"
                " VALUES (%s, %s, 'standard', %s, NULL, %s, %s, %s)",
                [(ref, org.id, icons[index % len(icons)], founder.id, at, gone) for ref, index, at, gone in type_rows],
            )
            cursor.executemany(
                "INSERT INTO hub.resolution (id, org_id, position, created_by, created_at, archived_at)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                [(ref, org.id, index, founder.id, at, gone) for ref, index, at, gone in resolution_rows],
            )
        events = [
            org.seal(founder, "type.profile", {"name": f"Type {index:03d}"}, scope="org", ref=ref)
            for ref, index, _at, _gone in type_rows
        ]
        events += [
            org.seal(founder, "resolution.profile", {"name": f"Resolution {index:03d}"}, scope="org", ref=ref)
            for ref, index, _at, _gone in resolution_rows
        ]
        self.store(founder, events)

    def timeline(self, org: Org, author: str, topic: str, epics: Sequence[str], links: int) -> None:
        """`epics` epics of `topic` with their start and due dates, two weeks apart and ten days long from 60 days ago,
        and `links` `blocks` links from each epic to the next one, every fifth one late (the next starts before its
        blocker ends): rows written directly like the tasks themselves (WM-22, `timeline_*` of `COUNTS`)."""
        first = now().date() - timedelta(days=60)
        rows = [
            (topic, first + timedelta(days=14 * index), first + timedelta(days=14 * index + 9), epic)
            for index, epic in enumerate(epics)
        ]
        created = now()
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "UPDATE hub.task SET issue_type = 'epic', topic_id = %s, start_date = %s, due_date = %s WHERE id = %s",
                rows,
            )
            cursor.executemany(
                "INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
                " VALUES (%s, %s, %s, %s, 'blocks', %s, %s)",
                [
                    (str(uuid7()), org.id, epics[index], epics[index + 1], author, created)
                    for index in range(min(links, len(epics) - 1))
                ],
            )
            # every fifth link late: the blocked epic starts a week before its blocker ends
            cursor.executemany(
                "UPDATE hub.task SET start_date = %s WHERE id = %s",
                [
                    (first + timedelta(days=14 * (index + 1) - 7), epics[index + 1])
                    for index in range(0, min(links, len(epics) - 1), 5)
                ],
            )

    def todos(self, founder: Actor, org: Org, task: str, count: int) -> None:
        """`count` to-dos of `task` written by the founder, every seventh dropped by the founder, the rest open
        (`todos` of `COUNTS`): rows without content inserted directly like the tasks themselves, with the task's count
        of open to-dos the hub keeps, and the text of each sealed as the event `task.todo` of its creator (`ref` the
        to-do), as a browser stores it before it adds the to-do."""
        start = now() - timedelta(days=1)
        rows: list[tuple[Any, ...]] = []
        for index in range(count):
            at = start + timedelta(minutes=index)
            dropped = index % 7 == 6
            rows.append(
                (
                    str(uuid7()),
                    org.id,
                    org.wg,
                    task,
                    index + 1,
                    founder.id,
                    at,
                    "dropped" if dropped else "open",
                    at,
                    founder.id if dropped else None,
                )
            )
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, created_by, created_at,"
                " state, state_at, dropped_by) VALUES (%s, %s, %s, %s, %s, 'person', %s, %s, %s, %s, %s)",
                rows,
            )
            open_todos = sum(1 for row in rows if row[7] == "open")
            cursor.execute("UPDATE hub.task SET open_todos = %s WHERE id = %s", (open_todos, task))
        events = [
            org.seal(founder, "task.todo", {"text": f"Volume to-do {row[4]:03d}"}, ref=row[0], task=task)
            for row in rows
        ]
        self.store(founder, events)

    def children(self, parent: str, children: Sequence[str]) -> None:
        """`parent` an epic and `children` its stories (work management, WM-08; `children` of `COUNTS`): rows written
        directly like the tasks themselves, through the hub's triggers, which check the tree (`task_tree`: one level
        above, one workgroup) and gave every task its rank on insert."""
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.execute("UPDATE hub.task SET issue_type = 'epic' WHERE id = %s", (parent,))
            cursor.executemany(
                "UPDATE hub.task SET issue_type = 'story', parent_id = %s WHERE id = %s",
                [(parent, child) for child in children],
            )

    def watchers(self, org: Org, task: str, people: Sequence[str], counts: dict[str, int]) -> None:
        """The open watches of `task` by `people` and the work logs of its first person, every tenth voided (work
        management, WM-17; `watchers` and `worklogs` of `COUNTS`): rows without content, inserted directly like the
        tasks themselves; a watch the hub already holds (the creator's) is kept as it is."""
        start = now() - timedelta(days=2)
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source)"
                " VALUES (%s, %s, %s, %s, %s, 'manual') ON CONFLICT DO NOTHING",
                [
                    (str(uuid7()), task, org.id, person, start + timedelta(seconds=index))
                    for index, person in enumerate(people)
                ],
            )
            rows: list[tuple[Any, ...]] = []
            for index in range(counts["worklogs"]):
                at = start + timedelta(minutes=index)
                voided = index % 10 == 9
                rows.append(
                    (
                        str(uuid7()),
                        org.id,
                        task,
                        people[0],
                        at,
                        1800,
                        at,
                        people[0],
                        at if voided else None,
                        people[0] if voided else None,
                    )
                )
            cursor.executemany(
                "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by,"
                " voided_at, voided_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )

    def core_pulls(
        self,
        org: Org,
        task: str,
        count: int,
        *,
        starts: tuple[Actor, int] | None = None,
        list_rows: int = 0,
        notes: int = 0,
        runs: int = 0,
    ) -> None:
        """`count` pull requests of a core repository linked to the big task (TASK-GLANCE; the glance lists at most
        100): every third one merged with its stages on `staging` (reached) and `main` (outstanding), the others open,
        and after them the open release pull requests of the repository's flow, linked to no task, as the pull reader of
        ADR-1137 and the job `glance.stages` write them - rows without content, inserted directly like the tasks
        themselves. `starts` (the actor and the number) adds the starts of checks of its first pull request
        (`ci_starts`), `list_rows` the branches and the two lists of the repository (`core_lists`), `notes` the
        notes of the big task about that first pull request (`pull_notes`), `runs` the measuring runs of the repository
        (`measuring_runs`)."""
        start = now() - timedelta(days=1)
        repo = str(uuid7())
        sha = "a" * 40
        pulls: list[tuple[Any, ...]] = []
        links: list[tuple[Any, ...]] = []
        stages: list[tuple[Any, ...]] = []
        # the class, `counted`, `merge_ready` and `release` the hub derives at write time (`agent_hub.pulls.derive`),
        # so the seed stores a pull request as the reader of ADR-1137 does: a release pull request is class `release`
        # and never counted
        flow = core_flows()["dfxswiss/agent"]  # the flow of the core repository (`core_repos.json`)
        counting = derive.counting_base(flow, flow[0])

        def pull(number: int, title: str, state: str, branches: tuple[str, str]) -> tuple[Any, ...]:
            base, head = branches
            at = start + timedelta(minutes=number)  # the higher number the newer one, as on GitHub
            done = at if state == "merged" else None
            facts = derive.Facts(state=state, draft=False, title=title, labels=(), base=base, head=head, head_sha=sha)
            found = derive.derive(facts, counting)
            return (
                str(uuid7()), org.id, repo, number, title, "volume", False, state, base, head, sha, at, at, done, done,
                found.pull_class, found.counted, found.merge_ready, found.release, start,
            )  # fmt: skip

        for number in range(1, count + 1):
            at = start + timedelta(minutes=number)
            merged = number % 3 == 0
            state = "merged" if merged else "open"
            pulls.append(pull(number, f"Volume pull request {number}", state, ("develop", f"feature-{number}")))
            links.append((str(uuid7()), org.id, repo, number, task, str(uuid7()), at))
            if merged:
                stages.append((str(uuid7()), org.id, repo, number, "staging", "reached", "ancestor", at, sha, at))
                stages.append((str(uuid7()), org.id, repo, number, "main", "outstanding", None, None, None, at))
        # the two open release pull requests of the release flow (`develop` -> `staging`, then `staging` -> `main`),
        # opened after every feature pull request (the higher number the newer one, as on GitHub) and linked to no
        # task: the one page lists them apart (ADR-1516 section 10), and the outstanding `main` stage of every merged
        # pull request above names the open `staging` -> `main` one as its release pull request (TASK-GLANCE)
        for offset, (head, base) in enumerate(pairwise(flow)):
            pulls.append(pull(count + 1 + offset, f"Release: {head} -> {base}", "open", (base, head)))
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            # read and reconciled now, as the reader of ADR-1137 leaves it; `read_core` keeps the read current
            cursor.execute(
                "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, read_at,"
                " reconciled_at) VALUES (%s, %s, 'dfxswiss/agent', %s, 'ok', 60, %s, %s)",
                (repo, org.id, start, now(), now()),
            )
            cursor.executemany(
                "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
                " head_sha, created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release,"
                " read_at, written_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
                " %s, %s, %s, %s, 'reconcile')",
                pulls,
            )
            cursor.executemany(
                "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
                links,
            )
            cursor.executemany(
                "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at,"
                " carrier_sha, checked_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                stages,
            )
        if starts is not None:
            self.ci_starts(org, *starts)
        self.core_lists(org, list_rows)
        self.pull_notes(org, task, notes)
        self.measuring_runs(org, runs)
        self.measuring_given_up(org, task, runs)

    def core_lists(self, org: Org, count: int) -> None:
        """The branches of the core repository of `core_pulls` and on `develop` its two lists with `count` rows each, as
        the pull reader writes them (ADR-2784) - every tenth row red, every ninth never run, every eighth ignored -, and
        a tenth as many tests its code skips (ADR-3234). A shrunken data set of 0 writes nothing."""
        if count <= 0:
            return
        at = now()

        def entry(index: int) -> lists.Row:
            name = f"volume entry {index}"
            if index % 9 == 8:
                return lists.Row(name, lists.NEVER)
            result = "fail" if index % 10 == 9 else "pass"
            until = at + timedelta(days=1 + index % 20) if index % 8 == 7 else None
            return lists.Row(name, lists.RUN, at - timedelta(hours=index % 90), float(index % 200), 1, result, until)

        with self.pool.connection() as connection, connection.transaction():
            row = connection.execute(
                "SELECT id, org_id FROM hub.core_repo WHERE org_id = %s AND full_name = 'dfxswiss/agent'", (org.id,)
            ).fetchone()
            assert row is not None
            repo = SimpleNamespace(id=row[0], org_id=row[1])
            for branch in core_flows()["dfxswiss/agent"]:
                connection.execute(
                    "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci, read_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, 'success', %s)",
                    (str(uuid7()), org.id, repo.id, branch, at, "a" * 40, at),
                )
            found = {spec: sha * 40 for spec, sha in zip(lists.specs("dfxswiss/agent", ["develop"]), "bc", strict=True)}
            for wanted in lists.see(connection, repo, tuple(found), found, at)[1]:
                lists.write(connection, repo, wanted, [entry(index) for index in range(count)], at)
            read = skips.reserve(connection, at)
            assert read is not None
            kinds = {
                (f"tests/volume-{index % 7}.test.ts", index + 1): skips.KINDS[index % 4] for index in range(count // 10)
            }
            skips.write(connection, read, kinds, at)

    def red_branch(self, org: Org, count: int) -> None:
        """`main` of the core repository of `core_pulls` is red by a defect of the code (ADR-4679): more failed checks
        than its card shows, and the numbers 1 to `count` as the pull requests in question, at most the 200 a cause
        names. The rows are inserted directly while the hub runs: the head has no check, so the judge of the branches
        waits for one and leaves the branch red, and the last attempt of the repair failed (ADR-4983), so the hub orders
        none in this data set. A shrunken data set of 0, or one without the branch, writes nothing."""
        if count <= 0:
            return
        at = now()
        head, red, cause = "a" * 40, str(uuid7()), str(uuid7())
        checks = [f"volume check {index:02}" for index in range(12)]
        with self.pool.connection() as connection, connection.transaction():
            row = connection.execute(
                "UPDATE hub.core_branch b SET ci = 'failure', light_state = 'red', light_since = %s"
                " FROM hub.core_repo r"
                " WHERE r.id = b.repo_id AND r.org_id = %s AND r.full_name = 'dfxswiss/agent' AND b.name = 'main'"
                " RETURNING b.id, r.id",
                (at, org.id),
            ).fetchone()
            if row is None:
                return
            connection.execute(  # the judge may have seen the head already
                "INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, seen_at, kinds)"
                " VALUES (%s, %s, %s, %s, ARRAY['code'])"
                " ON CONFLICT (branch_id, head_sha) DO UPDATE SET kinds = EXCLUDED.kinds",
                (row[0], org.id, head, at),
            )
            connection.execute(
                "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks)"
                " VALUES (%s, %s, %s, %s, %s, %s)",
                (red, org.id, row[0], at, head, checks),
            )
            connection.execute(
                "INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries,"
                " entries_total, first_red_sha, last_good_sha, unjudged, pulls, pulls_unnamed, checks)"
                " VALUES (%s, %s, %s, 'code', 'failed_check', %s, '[]', 0, %s, %s, 0, %s, 0, %s)",
                (cause, org.id, red, at, head, "c" * 40, list(range(1, min(count, 200) + 1)), checks),
            )
            connection.execute(
                "INSERT INTO hub.core_branch_repair (id, org_id, repo_id, cause_id, state, reason, attempt, head_sha,"
                " since) VALUES (%s, %s, %s, %s, 'person', 'gave_up', 3, %s, %s)",
                (str(uuid7()), org.id, row[1], cause, head, at),
            )

    def measuring_runs(self, org: Org, count: int) -> None:
        """`count` nightly measuring runs of the core repository of `core_pulls` (ADR-2852), the newest last night,
        every tenth failed and the others done, and before them `count` nights without a run, each reason in turn - rows
        without content, inserted directly like the core pull requests."""
        start = now()
        rows: list[tuple[Any, ...]] = []
        for index in range(count):
            at = start - timedelta(days=index + 1)
            failed = index % 10 == 9
            state, reason = ("failed", "nothing_measured") if failed else ("done", None)
            written = (None, None) if failed else ("b" * 40, index + 1)
            rows.append(
                (
                    str(uuid7()),
                    org.id,
                    "a" * 40,
                    at.date(),
                    state,
                    reason,
                    *written,
                    at,
                    at + timedelta(hours=5),
                    org.id,
                )
            )
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, reason, commit_sha, number,"
                " created_at, ended_at) SELECT %s, %s, r.id, %s, %s, %s, %s, %s, %s, %s, %s FROM hub.core_repo r"
                " WHERE r.org_id = %s AND r.full_name = 'dfxswiss/agent'",
                rows,
            )
            silent = [start - timedelta(days=2 * count - index) for index in range(count)]
            cursor.executemany(
                "INSERT INTO hub.measuring_night (id, org_id, repo_id, night, reason, closed_at)"
                " SELECT %s, %s, r.id, %s, %s, %s FROM hub.core_repo r"
                " WHERE r.org_id = %s AND r.full_name = 'dfxswiss/agent'",
                [
                    (str(uuid7()), org.id, at.date(), nights.REASONS[index % len(nights.REASONS)], at, org.id)
                    for index, at in enumerate(silent)
                ],
            )

    def measuring_given_up(self, org: Org, task: str, count: int) -> None:
        """The setting of the measuring runs with `count` rows of develop that need a person, as the hub stores them
        (ADR-2852). A shrunken data set of 0 writes nothing."""
        if count <= 0:
            return
        at = now()
        kinds = (("no_room", 3, None), ("to_merge", 0, 4851), ("not_merged", 3, 4852))
        rows = [
            {
                "repo": "dfxswiss/agent",
                "alias": None,
                "list": "test-results",
                "entry": f"volume/{index:04}",
                "due_at": format_time(at + timedelta(minutes=index)),
                "tries": tries,
                "reason": reason,
                "number": number,
            }
            for index in range(count)
            for reason, tries, number in (kinds[index % len(kinds)],)
        ]
        with self.pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, set_by, set_at, given_up,"
                " given_up_at) SELECT %s, t.id, 30, t.owner_id, %s, %s, %s FROM hub.task t WHERE t.id = %s",
                (org.id, at, Jsonb({"total": count, "rows": rows}), at, task),
            )

    def ci_starts(self, org: Org, founder: Actor, count: int) -> None:
        """`count` starts of checks of the first pull request of `core_pulls` in the volume workgroup
        (docs/platform/pull-request-records.md, "The comments end"), more than one page of the hub's 20, newest last:
        taken by a device, every tenth refused `unknown_check`, the newest one open - rows without content, inserted
        directly like the core pull requests themselves."""
        start = now() - timedelta(days=1)
        device = str(uuid7())
        rows: list[tuple[Any, ...]] = []
        for index in range(count):
            at = start + timedelta(minutes=index)
            state = "open" if index == count - 1 else "refused" if index % 10 == 9 else "taken"
            ended = None if state == "open" else at
            rows.append(
                (
                    str(uuid7()), org.id, org.wg, 1, "a" * 40, ["nope"] if state == "refused" else ["e2e"][: index % 2],
                    founder.id, state, "unknown_check" if state == "refused" else None, at, ended,
                    None if ended is None else device,
                )
            )  # fmt: skip
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason,"
                " created_at, ended_at, device_id) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, %s, %s, %s, %s, %s, %s,"
                " %s, %s)",
                rows,
            )

    def pull_settings(self, org: Org, founder: Actor, people: Sequence[str], counts: dict[str, int]) -> None:
        """The red `main` of the core repository, then the org's settings about its pull requests: the overview's
        repositories and when the hub merges; then who may merge, and what the open release pull request brings."""
        self.red_branch(org, counts["red_branch_pulls"])
        self.pull_overview(org, founder, counts["pull_overview"])
        self.merge_rules(org, founder, counts["merge_rules"])
        self.merges(org, founder, people, counts["merges"], counts["merge_transitions"])
        self.release(org, counts["core_pulls"], counts["release_entries"])

    def merge_rules(self, org: Org, founder: Actor, count: int) -> None:
        """`count` rules of when the hub merges, one per repository into `develop`, for everybody's and for the admins'
        pull requests in turn, as an admin's `PUT` stores them (`agent_hub.automerge.mergerules`), held to its bound."""
        at = now()
        rows = [
            (org.id, f"volume-org/volume-repo-{index}", "admins" if index % 2 else "all", founder.id, at)
            for index in range(min(count, mergerules.RULES_MAX))
        ]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_by, set_at)"
                " VALUES (%s, %s, 'develop', 'review1', %s, %s, %s)",
                rows,
            )

    def pull_notes(self, org: Org, task: str, count: int) -> None:
        """`count` notes of the big task about the first pull request of `core_pulls` (ADR-2925), each class in turn,
        newest last - the clear facts without a sealed text, inserted directly like the core pull requests."""
        start = now() - timedelta(days=1)
        session = str(uuid7())
        classes = ("merge_blocker", "task_todo", "hint", "measurement")
        rows = [
            (str(uuid7()), org.id, org.wg, classes[at % 4], "a" * 40, session, task, start + timedelta(minutes=at))
            for at in range(count)
        ]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.pull_note (id, org_id, wg_id, repo_id, number, class, head_sha, session_id, task_id,"
                " at) SELECT %s, %s, %s, id, 1, %s, %s, %s, %s, %s FROM hub.core_repo"
                " WHERE full_name = 'dfxswiss/agent' AND unlisted_at IS NULL",
                rows,
            )

    def merges(self, org: Org, founder: Actor, people: Sequence[str], count: int, transitions: int = 0) -> None:
        """`count` merge grants of the volume workgroup and as many merge managers of its organization (ADR-1660; the
        lists `merge.grants` and `merge.managers`, more than one page of the hub), every fourth grant open and every
        tenth manager live, and one ended merge of the first pull request of `core_pulls` - rows without content,
        inserted directly like the core pull requests themselves. The audit has `transitions` of that merge, written
        as the hub writes them (`merging.requests.audit`): taken by the executor and put back in turn, the last one
        its end."""
        if count <= 0:
            return
        start = now() - timedelta(days=1)
        names = [founder.id, *people]
        grants: list[tuple[Any, ...]] = []
        managers: list[tuple[Any, ...]] = []
        for index in range(count):
            at = start + timedelta(minutes=index)
            person = names[index % len(names)]
            ended = (None, None) if index % 4 == 0 else (founder.id, at)
            grants.append(
                (str(uuid7()), org.id, org.wg, person, f"volume-org/volume-repo-{index}", founder.id, at, *ended)
            )
            # a person holds the right at most once at a time
            ended = (None, None) if index % 10 == 0 and index < len(names) else (founder.id, at)
            managers.append((str(uuid7()), org.id, person, founder.id, at, *ended))
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, set_by, set_at,"
                " revoked_by, revoked_at) VALUES (%s, %s, %s, %s, %s, 'develop', false, %s, %s, %s, %s)",
                grants,
            )
            cursor.executemany(
                "INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at, ended_by, ended_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                managers,
            )
            cursor.execute(
                "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
                " idempotency_key, state, created_at, updated_at, ended_at) VALUES (%s, %s, %s, 'dfxswiss/agent', 1,"
                " 'develop', %s, 'hub', 'coordinator', 'volume-merge-1', 'cancelled', %s, %s, %s)",
                (str(uuid7()), org.id, org.wg, "a" * 40, start, start, start),
            )
            row = connection.execute(
                f"SELECT {merge_requests.COLUMNS} FROM hub.merge_request WHERE org_id = %s AND repo = 'dfxswiss/agent'"
                " AND number = 1",
                (org.id,),
            ).fetchone()
            assert row is not None
            columns = [name.strip() for name in merge_requests.COLUMNS.split(",")]
            first = now() - timedelta(seconds=transitions)
            with audit_chain.held(connection):
                for index in range(transitions):
                    event, state = ("claimed", "running") if index % 2 else ("requeued", "queued")
                    if index == 0:
                        event = "queued"
                    elif index == transitions - 1:
                        event = state = "cancelled"
                    changed = {"state": state, "attempts": min((index + 1) // 2, 10)}
                    merge_requests.audit(
                        connection,
                        tuple(changed.get(name, value) for name, value in zip(columns, row, strict=True)),
                        event,
                        now=first + timedelta(seconds=index),
                        actor=None,
                    )

    def release(self, org: Org, pulls: int, count: int) -> None:
        """What the open release pull request `staging` -> `main` of `core_pulls` (its last one, `pulls` + 2) brings, as
        the hub's background reads keep it (ADR-1821 section 12): `count` checks of its head, `count` pull requests, as
        many migrations and one switch, read of exactly its head and the head of `main`. Every check is green: a red one
        would hold the release on `/github/DFXswiss` in a line of its own."""
        if count <= 0:
            return
        # a head of its own: the checks belong to it, and every other pull request of the data set shares one head
        number, head, main, at = pulls + 2, RELEASE_HEAD, RELEASE_BASE, now()
        migrations = {"hub": [f"20261224{index:06}_volume" for index in range(count)], "runner": []}
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "UPDATE hub.core_pull SET head_sha = %s WHERE org_id = %s AND number = %s", (head, org.id, number)
            )
            connection.execute(
                "INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, read_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (org.id, number, head, main, at),
            )
            connection.execute(
                "INSERT INTO hub.release_overview (org_id, number, head_sha, base_sha, contained, contained_total,"
                " migrations, switches, read_at, required, rules_read_at) VALUES (%s, %s, %s, %s, %s, %s, %s,"
                " ARRAY['volume_switch'], %s, ARRAY[]::text[], %s)",
                (org.id, number, head, main, list(range(count, 0, -1)), count, Jsonb(migrations), at, at),
            )
            connection.execute(
                "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
                " github_id, read_at) SELECT gen_random_uuid(), r.org_id, r.id, %s, 'check_run', 'volume',"
                " 'check ' || n, 'completed', 'success', n, %s"
                " FROM hub.core_repo r, generate_series(1, %s::int) n"
                " WHERE r.org_id = %s AND r.full_name = 'dfxswiss/agent'",
                (head, at, count, org.id),
            )

    def pull_overview(self, org: Org, founder: Actor, count: int) -> None:
        """The org's setting of the open pull request overview with `count` repositories (ADR-1516 section 1), the core
        repository of `core_pulls` first, as an admin's `PUT` stores it - one row, inserted directly like the core pull
        requests themselves (the reader's list is the core organization's only, so nothing else follows). A shrunken
        data set of 0 writes no row; more than `MAX_REPOS` is held to it, as the table's bound is."""
        count = min(count, overview.MAX_REPOS)
        if count <= 0:
            return
        repos = ["DFXswiss/agent", *(f"volume-org/volume-repo-{index}" for index in range(1, count))]
        with self.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
                (org.id, repos, founder.id, now()),
            )

    def platform_invites(self, count: int) -> None:
        """Open platform invitations at the list cap, appended to the platform log in batches of 500."""
        expires = format_time(now() + EXPIRES)
        bodies = []
        for _ in range(count):
            code = invite_format.invite_secrets(invite_format.generate_code())
            bodies.append(
                {"type": "user_invite", "invite_id": code.invite_id, "pk_inv": code.pk_inv, "expires": expires}
            )
        for part in chunks(bodies, 500):
            self.director.append(*part)

    def community(self, founder: Actor, count: int, muted: Sequence[Actor] = ()) -> None:
        """`count` community messages of the founder over the last 20 days, sealed under the community key, and the
        members `muted`.

        No other member of a lane holds the key (decisions/HOT-21.md; `community_mutes`): the founder creates epoch 1
        with its self-wrap (14-community.md section 4.2, the first member) and holds the key, so it hands the key to
        the browser users of the volume project when they first open the community (`serve_community`).
        """
        user = UUID(founder.id)
        epoch = 1
        key = secrets.token_bytes(32)
        own = community_format.wrap_community_key(
            founder.identity.kem_public(), epoch=epoch, recipient=founder.id, key=key
        )
        own_sig = community_format.sign_community_wrap(
            founder.identity.sig, epoch=epoch, recipient=founder.id, wrap_text=own
        )
        check = b64u_encode(community_format.key_check(key, epoch))
        with self.pool.connection() as connection, connection.transaction():
            community_store.join(connection, user, now())
            community_keys.create_epoch(
                connection, user, epoch=epoch, check_text=check, wrap_text=own, signature=own_sig, now=now()
            )
        self.community_key = (epoch, key)
        start = now() - timedelta(days=20)
        step = timedelta(days=20) / max(count, 1)
        messages = []
        for index in range(count):
            at = start + step * index
            text = f"Volume message {index}" + (" with a link https://example.com/page" if index % 10 == 0 else "")
            if index % 50 == 0:
                text = "\n".join(f"line {line} of a long community message" for line in range(40))
            header = community_format.new_header(id=str(uuid7()), author=founder.id, epoch=epoch, ts=format_time(at))
            body = community_format.body_bytes("Volume founder", text)
            messages.append((at, community_format.seal_message(key, header, body, founder.identity.sig)))
        for part in chunks(messages, 500):
            with self.pool.connection() as connection, connection.transaction():
                for at, message in part:
                    community_store.post(connection, user, message, at)
        self.community_mutes(founder, muted)

    def community_mutes(self, founder: Actor, members: Sequence[Actor]) -> None:
        """The members `members` join the community and are muted by the founder, one an hour up to now; they hold no
        key and write nothing, so the founder stays the only one who hands the key out."""
        start = now() - timedelta(hours=len(members))
        with self.pool.connection() as connection, connection.transaction():
            for index, member in enumerate(members):
                at = start + timedelta(hours=index)
                community_store.join(connection, UUID(member.id), at)
                community_store.set_mute(connection, UUID(founder.id), UUID(member.id), True, at)

    # --- the founder as community key holder ---

    def serve_community(self) -> int:
        """Seals the community key to every open key request (as a holder's browser does on the `request` frame) and
        announces it to the requester; the number of requests served."""
        assert self.org is not None
        if self.community_key is None:
            return 0
        epoch, key = self.community_key
        founder = self.org.founder
        holder = UUID(founder.id)
        with self.pool.connection() as connection, connection.transaction():
            requests = community_keys.open_requests(connection, holder, 100, now())
            wraps = []
            for request in requests:
                wrap = community_format.wrap_community_key(
                    b64u_decode(request["kem_pub"], 32), epoch=epoch, recipient=request["id"], key=key
                )
                sig = community_format.sign_community_wrap(
                    founder.identity.sig, epoch=epoch, recipient=request["id"], wrap_text=wrap
                )
                wraps.append({"request": request["id"], "epoch": epoch, "wrap": wrap, "sig": sig})
            served = community_keys.wrap_requests(connection, holder, wraps, now()) if wraps else []
            requesters = [acting_user(connection, user) for user in served]
            seq = community_store.head_seq(connection)
        for requester in requesters:
            publish(Audience(kind="user", id=requester), "community", {"change": "key", "seq": seq})
        return len(served)

    def read_core(self) -> None:
        """Marks the core repository of `core_pulls` read and reconciled now, as the reader of ADR-1137 does about once
        a minute: the lane runs no GitHub reader, and a read older than `overview.STALE_SECONDS` (also one of a cached
        data set) is no current count, so its page of open pull requests (ADR-1516 section 5) would list no row. Both
        columns are bump columns of the row's history trigger: no version is kept.

        Its past counts as read too, as the job `pulls.lives` leaves it, which asks GitHub: all of its pull requests are
        the hub's own rows, so the chart of the open pull requests over time is complete (ADR-1516 section 17)."""
        org = self.org
        if org is None:
            return
        at = now()
        with self.pool.connection() as connection:
            connection.execute(
                "UPDATE hub.core_repo SET read_at = %s, reconciled_at = %s"
                " WHERE org_id = %s AND full_name = 'dfxswiss/agent' AND unlisted_at IS NULL",
                (at, at, org.id),
            )
            connection.execute(
                "INSERT INTO hub.pull_life_repo (repo_id, org_id, read_at, due_at, counted_at)"
                " SELECT r.id, r.org_id, %s, %s, %s FROM hub.core_repo r WHERE r.org_id = %s"
                " AND r.full_name = 'dfxswiss/agent' AND r.unlisted_at IS NULL"
                " ON CONFLICT (repo_id) DO UPDATE SET read_at = EXCLUDED.read_at, due_at = EXCLUDED.due_at,"
                " counted_at = EXCLUDED.counted_at",
                (at, at + timedelta(days=1), at, org.id),
            )

    def serve_round(self, read: float | None) -> float | None:
        """One round of `serve_forever`: `read_core` in the first round (`read` None) and once `READ_CORE_SECONDS` have
        passed since the newest one at `read` (`time.monotonic`), then `serve_community`; the time of the newest
        `read_core`. A round that fails leaves `read` as it was, so the next round reads again."""
        if read is None or time.monotonic() - read >= READ_CORE_SECONDS:
            self.read_core()
            read = time.monotonic()
        self.serve_community()
        return read

    def serve_forever(self) -> None:
        """`serve_round` once a second for the rest of the process (a failed round is tried again; a failure is printed
        once until it changes)."""
        last = ""
        read: float | None = None
        while True:
            try:
                read = self.serve_round(read)
                last = ""
            except Exception as error:  # printed; the next round tries again
                if str(error) != last:
                    print(f"volume: core read or community key service failed: {error}", flush=True)
                last = str(error)
            time.sleep(1.0)

    # --- the cached data set (decisions/HOT-21.md) ---

    def export(self, state: Json) -> Json:
        """What this process knows beyond the database: the seed's answer, keys and ids of the follow-up routes."""
        assert self.org is not None
        assert self.device is not None
        assert self.community_key is not None

        def actor(item: Actor) -> Json:
            raw = item.identity.kem.private_bytes_raw(), item.identity.sig.private_bytes_raw()
            return {"id": item.id, "kind": item.kind, "kem": b64u_encode(raw[0]), "sig": b64u_encode(raw[1])}

        return {
            "state": state,
            "org": {
                "id": self.org.id,
                "wg": self.org.wg,
                "founder": actor(self.org.founder),
                "keys": [
                    [scope, scope_id, epoch, b64u_encode(key)]
                    for (scope, scope_id, epoch), key in self.org.keys.items()
                ],
            },
            "device": actor(self.device),
            "live": [list(item) for item in self.live],
            "workvm": self.workvm,
            "unseedable": self.unseedable,
            "root_key": b64u_encode(self.root_key),
            "community": [self.community_key[0], b64u_encode(self.community_key[1])],
        }

    def restore(self, saved: Json, *, serve: bool = True) -> None:
        """Takes over an exported state (its database restored next to it) and serves the community key."""

        def actor(item: Json) -> Actor:
            identity = Identity.from_raw(b64u_decode(str(item["kem"])), b64u_decode(str(item["sig"])))
            return Actor(str(item["id"]), str(item["kind"]), identity)

        org = saved["org"]
        self.org = Org(str(org["id"]), str(org["wg"]), actor(org["founder"]))
        self.org.keys = {(str(a), str(b), int(c)): b64u_decode(str(d)) for a, b, c, d in org["keys"]}
        self.device = actor(saved["device"])
        self.director.identities[self.device.id] = self.device.identity
        self.live = [(str(task), str(session)) for task, session in saved["live"]]
        self.workvm = saved["workvm"]
        self.unseedable = dict(saved["unseedable"])
        self.root_key = b64u_decode(str(saved["root_key"]))
        self.community_key = (int(saved["community"][0]), b64u_decode(str(saved["community"][1])))
        state = dict(saved["state"])
        with self.lock:
            self.state = {**state, "data": {**state["data"], "cached": True}}
        if serve:
            threading.Thread(target=self.serve_forever, daemon=True).start()

    # --- follow-up routes ---

    def admin_invite(self) -> Json:
        """A new admin invitation of the volume org with a real package (the joiner opens it)."""
        org = self.org
        if org is None:
            raise RuntimeError("the volume data set is not seeded")
        founder = org.founder
        with self.lock:
            self.reload_entries(org)
            code = invite_format.generate_code()
            found = invite_format.invite_secrets(code)
            first = len(org.entries)
            org.add(
                "invite",
                founder,
                invite_id=found.invite_id,
                pk_inv=found.pk_inv,
                kind="user",
                role="admin",
                wgs={},
                expires=format_time(now() + EXPIRES),
            )
            package = {
                "v": invite_format.PACKAGE_VERSION,
                "org": org.id,
                "org_name": "Volume",
                "wg_names": {org.wg: "Volume work"},
                "founder": b64u_encode(founder.identity.sig_public()),
                "head": {"seq": first, "hash": entry_hash(org.entries[-1])},
                "keys": [
                    {"scope": scope, "scope_id": scope_id, "epoch": epoch, "key": b64u_encode(key)}
                    for (scope, scope_id, epoch), key in sorted(org.keys.items())
                ],
                "hub_key": self.director.hub_key(),
            }
            sealed = b64u_decode(invite_format.seal_package(found, package))
            self.batch(founder, first, extra=self.invite_rows([(found.invite_id, "user", first, sealed)], founder))
        return {"code": invite_format.format_code(code)}

    def reload_entries(self, org: Org) -> None:
        """The stored log of the org (joined browser users append their own `accept` entries)."""
        with self.pool.connection() as connection:
            org.entries = [
                json.loads(row[0])
                for row in connection.execute(
                    "SELECT entry_text FROM hub.membership_entry WHERE org_id = %s ORDER BY seq", (org.id,)
                )
            ]

    def joined(self, user_id: str) -> Json:
        """Notifications and the platform role `inviter` of a joined user (its `accept` extended the org log)."""
        org = self.org
        if org is None:
            raise RuntimeError("the volume data set is not seeded")
        with self.lock:
            self.reload_entries(org)
        counts = self.status().get("data", {}).get("counts", COUNTS)
        start = now() - timedelta(days=10)
        kinds = ("whiteboard.entry", "task.idle", "task.failed")
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            tasks = [
                str(row[0])
                for row in connection.execute(
                    "SELECT id FROM hub.task WHERE wg_id = %s ORDER BY created_at DESC LIMIT 200", (org.wg,)
                )
            ]
            refs = [
                str(row[0])
                for row in connection.execute(
                    "SELECT id FROM hub.whiteboard_entry WHERE org_id = %s AND level = 'workgroup' LIMIT 200", (org.id,)
                )
            ]
            rows = []
            for index in range(int(counts["notifications"])):
                at = start + timedelta(minutes=index)
                kind = kinds[index % len(kinds)]
                board = kind == "whiteboard.entry"
                rows.append(
                    (
                        str(uuid7(int(at.timestamp() * 1000))),
                        user_id,
                        kind,
                        org.id,
                        org.wg,
                        None if board else tasks[index % len(tasks)],
                        refs[index % len(refs)] if board else None,
                        at,
                    )
                )
            cursor.executemany(
                "INSERT INTO hub.notification (id, recipient_id, kind, org_id, wg_id, task_id, ref, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                rows,
            )
        self.direct_messages(user_id, int(self.sizes()["direct_messages"]))
        self.approval_keys(user_id, int(self.sizes()["approval_keys"]))
        self.own_devices(user_id, self.sizes())
        # the page of the approval shows the release text only to a person with a live release grant
        with self.pool.connection() as connection, connection.transaction():
            self.release_grant(connection, org, user_id)
        self.director.append({"type": "role_grant", "subject": user_id, "role": "inviter"})
        self.fleet(self.sizes())
        return {}

    def approval_keys(self, user_id: str, count: int) -> None:
        """`count` active approval passkeys of the joined user (ADR-849 section 5): rows of `hub.approval_passkey`
        with a fresh P-256 public point each, as a registration stores them; content-free, so written directly."""
        start = now() - timedelta(days=1)
        rows = []
        for index in range(count):
            rows.append((secrets.token_bytes(16), user_id, p256_point(), start + timedelta(minutes=index)))
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)"
                " VALUES (%s, %s, %s, 0, %s)",
                rows,
            )

    def passkeys(self, user_id: str, count: int) -> None:
        """`count` sign-in passkeys of a seeded person, as a registration stores them (public keys only: nobody holds
        their private keys, so they sign nobody in): the single accesses of a member an admin reads."""
        start = now() - timedelta(days=30)
        rows = [
            (secrets.token_bytes(16), user_id, p256_point(), start + timedelta(days=index), now())
            for index in range(count)
        ]
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.passkey (credential_id, user_id, public_key, created_at, last_used_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                rows,
            )

    def own_devices(self, user_id: str, counts: Mapping[str, int]) -> None:
        """What the settings of the joined user list: `ended_agents` revoked agents, each label sealed to the user's
        key as a confirming browser seals it, and `push_devices` push subscriptions (more would only make the landing
        page longer). Their endpoints name a host that does not exist, so no push leaves the test."""
        start = now() - timedelta(days=30)
        reasons = ("revoked", "replaced", "session_ended")
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            row = connection.execute("SELECT kem_pub FROM hub.user_identity WHERE user_id = %s", (user_id,)).fetchone()
            if row is None:
                raise RuntimeError("the joined user has no identity")
            agents = []
            for index in range(counts["ended_agents"]):
                agent, keys, at = str(uuid7()), Identity.generate(), start + timedelta(days=index)
                label = agent_format.seal_label(
                    bytes(row[0]), agent, user_id, {"host": f"computer-{index:02d}", "name": "Agent"}
                )
                agents.append(
                    (agent, user_id, keys.kem_public(), keys.sig_public(), b64u_decode(label), secrets.token_bytes(32),
                     at, at + timedelta(minutes=10), at, at, at, at + timedelta(hours=5), reasons[index % len(reasons)])
                )  # fmt: skip
            cursor.executemany(
                "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, label_ct, claim_hash, created_at,"
                " expires_at, confirmed_at, claimed_at, last_used_at, revoked_at, revoked_reason)"
                " VALUES (%s, %s, %s, %s, 'revoked', %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                agents,
            )
            cursor.executemany(
                "INSERT INTO hub.push_subscription (id, user_id, endpoint, service, p256dh, auth, lang, created_at,"
                " updated_at) VALUES (%s, %s, %s, %s, %s, %s, 'en', %s, %s)",
                [
                    (str(uuid7()), user_id, f"https://push.invalid/{secrets.token_hex(16)}",
                     ("google", "apple", "mozilla")[index % 3], p256_point(), secrets.token_bytes(16),
                     start + timedelta(days=index), start + timedelta(days=index))
                    for index in range(counts["push_devices"])
                ],
            )  # fmt: skip

    def direct_messages(self, user_id: str, count: int) -> None:
        """`count` long direct messages of the founder to the joined user over the last 10 days (ADR-1050): one
        conversation of more than ten messages, sealed for the readers of the hub's verified log (the founder, the user
        and their agents) and stored through the hub's own check (`agent_hub.directmessages.store`), each with its
        notification - the conversation the user's messages page and its full list show."""
        org = self.org
        if org is None:
            raise RuntimeError("the volume data set is not seeded")
        founder = org.founder
        start = now() - timedelta(days=10)
        text = "\n".join(f"line {line} of a long direct message of the volume data set" for line in range(30))
        with self.pool.connection() as connection, connection.transaction():
            state = dm_store.org_state(connection, UUID(org.id), self.root_key)
            keys = {
                reader: b64u_decode(state.principals[reader].kem, 32)
                for reader in dm_store.readers(state, founder.id, user_id)
            }
            for index in range(count):
                at = start + timedelta(minutes=7 * index)
                message = dm_format.seal_message(
                    id=str(uuid7(int(at.timestamp() * 1000))),
                    org=org.id,
                    author=founder.identity.sig,
                    author_id=founder.id,
                    to=user_id,
                    reply_to="",
                    ts=format_time(at),
                    readers=keys,
                    text=f"Message {index + 1}\n{text}",
                )
                checked = dm_store.check(connection, founder.appender, message, self.root_key)
                dm_store.store(connection, checked, at)

    def sizes(self) -> dict[str, int]:
        """The sizes of this hub's data set: those of its seed, and `COUNTS` for a size the seed did not name."""
        return {**COUNTS, **self.status().get("data", {}).get("counts", {})}

    # --- the fleet of the platform overview (ADR-796; decisions/KOR-35.md section 20) ---

    def fleet(self, counts: Mapping[str, int]) -> None:
        """Once per hub: `fleet_devices` further platform devices (`FLEET_ONLINE` of them online), `fleet_orgs` foreign
        organizations with VMs, `fleet_device_orgs` that the volume device serves, and `fleet_vms` VMs over the devices
        in five of the six groups of the platform overview (`agent_hub.platform.fleet.GROUPS`): of 20 VMs
        10 run for a workgroup, 3 wait in the pool, 4 are work VMs of sessions (on the online devices: the hub lists a
        work VM only while it is sampled), 2 are stopped and 1 is broken. No runner reports a CI
        VM (the group `ci` is reserved), so the data set has none. Every device has central work starts that wait for
        it (`work_starts`)."""
        org, own = self.org, self.device
        if org is None or own is None:
            raise RuntimeError("the volume data set is not seeded")
        with self.lock:
            if self.fleet_seeded:
                return
            self.fleet_seeded = True
        devices = [own.id]
        for index in range(counts["fleet_devices"]):
            devices.append(self.director.create_device(index < FLEET_ONLINE, 2, 0, exclusive=False))
        online = devices[1 : 1 + FLEET_ONLINE]
        foreign = self.foreign_orgs(max(counts["fleet_orgs"], counts["fleet_device_orgs"]))
        self.serve(own.id, foreign[: counts["fleet_device_orgs"]])
        wgs = [org.wg, *(other.wg for other in foreign[: counts["fleet_orgs"]])]
        at = now()
        vms: list[tuple[str, str, str | None, str, datetime, datetime]] = []
        samples: list[Sample] = [("device", device, device, None, 3.2, 96 * GIB, "ready", 16, []) for device in devices]
        for index in range(counts["fleet_vms"]):
            kind = index % 20
            device = devices[(index // 20 + kind) % len(devices)]
            used = (20 + index * 37 % 75) * 8 * GIB // 100
            alarms = ["pressure"] if index % 23 == 0 else []
            if 13 <= kind <= 16:  # a work VM of a live session, on an online device
                if not online or not self.live:
                    continue
                device = online[index % len(online)]
                session = self.live[index % len(self.live)][1]
                samples.append(("workvm", "wvm-" + secrets.token_hex(4), device, session, 0.8, used, "running", 4, []))
                continue
            vm = "vm-" + secrets.token_hex(4)
            pool = 10 <= kind <= 12
            state = "pool" if pool else ("stopped" if kind == 17 else "stopping" if kind == 18 else "running")
            vms.append((vm, device, None if pool else wgs[index % len(wgs)], state, at, at))
            sampled = "broken" if kind == 19 else state
            samples.append(("vm", vm, device, None, 0.1 if pool else 0.6, used, sampled, 4, alarms))
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(VM_ROW, vms)
            # the first VM is one of the volume workgroup on its own device: it waits for the newest version, held
            hold = {"reason": "capacity", "since": format_time(at - timedelta(hours=3))}
            upgrade = {
                "golden_version": "golden-2",
                "golden_built_at": format_time(at - timedelta(hours=6)),
                "state": "waiting",
                "holds": [hold],
                "sessions": [],
            }
            cursor.execute("UPDATE hub.vm SET upgrade = %s WHERE id = %s", (Jsonb(upgrade), vms[0][0] if vms else ""))
            cursor.executemany(WORK_START_ROW, self.work_starts(devices, at))
            self.fleet_steps(cursor, devices, at)
        # the devices that are offline were sampled last ten minutes ago (stale); the online ones are sampled on
        self.sample([item for item in samples if item[2] not in online], at - timedelta(minutes=10))
        self.fleet_samples = [item for item in samples if item[2] in online]
        self.sample(self.fleet_samples, at)
        threading.Thread(target=self.sample_forever, daemon=True).start()

    @staticmethod
    def fleet_steps(cursor: psycopg.Cursor[Any], devices: Sequence[str], at: datetime) -> None:
        """The steps of the fleet's charts over the last `FLEET_STEP_HOURS` (ADR-3035), as the background pass
        (`agent_hub.platform.fleet_steps`) stores them: one row per device and 300-s step with ten measurements, all
        with a figure, the CPU, memory, disk and load of each device in a course of its own, the platform's step summed
        from them with the core-seconds of its work, and the pass's cursor over the whole span, so the charts of the
        platform overview and of a device's page are drawn (`web/e2e/volume/platform-fleet.spec.ts`)."""
        end = int(at.timestamp()) // FLEET_STEP * FLEET_STEP
        start = end - FLEET_STEP_HOURS * 3600
        device_rows: list[tuple[object, ...]] = []
        platform_rows: list[tuple[object, ...]] = []
        for number, seconds in enumerate(range(start, end + FLEET_STEP, FLEET_STEP)):
            ts = datetime.fromtimestamp(seconds, UTC)
            use_core_milli = 0
            for index, device in enumerate(devices):
                # a load between 20 and 85 % that rises and falls over the day, each device a little apart
                use = 200 + (number * 7 + index * 131) % 650
                cpu, memory, disk = use // 10, 30 + (number + index * 17) % 50, 40 + index * 9
                device_rows.append(
                    (device, FLEET_STEP, ts, 10, 10, cpu * 10, memory * 10, disk * 100, use * 10, FLEET_CORES)
                )
                use_core_milli += use * FLEET_CORES
            # the work measured in the step: half of the cores in use (core-seconds)
            core_seconds = FLEET_STEP * use_core_milli // 2000
            platform_rows.append(
                (FLEET_STEP, ts, len(devices), len(devices), FLEET_CORES * len(devices), use_core_milli, core_seconds)
            )
        cursor.executemany(DEVICE_STEP_ROW, device_rows)
        cursor.executemany(PLATFORM_STEP_ROW, platform_rows)
        cursor.execute(STEP_CURSOR, (datetime.fromtimestamp(end + FLEET_STEP, UTC), datetime.fromtimestamp(start, UTC)))

    def work_starts(self, devices: Sequence[str], at: datetime) -> list[tuple[object, ...]]:
        """The central work starts that wait for each of `devices` (WORK-DISK, `agent_hub.capacity.starts.waiting`): the
        rows of the hub's queue without content (`hub.work_start`), as `POST /v1/device/work-start` stores a ticket
        (one start of a live session asked by its device, without a grant), `WORK_STARTS_PER_DEVICE` per device,
        asked over the last hour and judged with every reason the hub gives (`starts.REASONS`, `ineligible` only on a
        start of kind `run` with its operation, ADR-1776; every seventh not judged yet), their lease a day ahead, so
        every row still waits while the lane runs - the rows of the platform overview's section of central work starts
        and its sub-page `/platform/fleet/work-starts`. None without a live session (a data set shrunk to none)."""
        if not self.live:
            return []
        rows: list[tuple[object, ...]] = []
        for number, device in enumerate(devices):
            judged = 0
            for index in range(WORK_STARTS_PER_DEVICE):
                position = number * WORK_STARTS_PER_DEVICE + index
                asked = at - timedelta(minutes=5 + (position * 7) % 55)
                reason = None
                if index % 7 != 6:  # every seventh not judged yet
                    reason = starts.REASONS[judged % len(starts.REASONS)]
                    judged += 1
                cpus = (2, 4, 8)[index % 3]
                # `ineligible` is the reason of a `test.run` only: a start of kind `run` with its operation (ADR-1776)
                run = reason == starts.INELIGIBLE
                kind = "run" if run else "ci" if index % 4 == 3 else "work"
                rows.append(
                    (
                        self.live[position % len(self.live)][1],
                        device,
                        secrets.token_hex(8),
                        cpus,
                        cpus * 2048,
                        cpus * 15 * 1024,
                        kind,
                        asked,
                        at + timedelta(days=1),
                        at + timedelta(days=1),
                        reason,
                        str(uuid7()) if run else None,
                    )
                )
        return rows

    def serve(self, device: str, orgs: Sequence[Org]) -> None:
        """`device` as an active member of `orgs`: the rows the hub keeps of it, without the entries of their logs,
        which no client of the volume run reads. The volume device, never the fleet device with the most VMs: the
        height of that one's page is measured, and the page lists ten organizations while its device needs
        attention."""
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
                " VALUES (%s, %s, 'device', 'device', 0)",
                [(org.id, device) for org in orgs],
            )

    def foreign_orgs(self, count: int) -> list[Org]:
        """`count` organizations the volume user is no member of, each with a founder of its own; two of three are
        private (the platform overview names such an org by its founder): the founder's platform invitation is appended
        like the open ones (`platform_invites`) and bound to the founder by `genesis`."""
        found = []
        for index in range(count):
            founder = Actor(str(uuid7()), "user", Identity.generate())
            other = Org(str(uuid7()), str(uuid7()), founder)
            other.keys = {("org", other.id, 1): secrets.token_bytes(32), ("wg", other.wg, 1): secrets.token_bytes(32)}
            invite = None
            if index % 3 != 2:
                code = invite_format.invite_secrets(invite_format.generate_code())
                invite = code.invite_id
                expires = format_time(now() + EXPIRES)
                self.director.append(
                    {"type": "user_invite", "invite_id": invite, "pk_inv": code.pk_inv, "expires": expires}
                )
            self.genesis(founder, other, f"Fleet org {index:02d}", private_invite=invite)
            found.append(other)
        return found

    def sample(self, samples: Sequence[Sample], at: datetime) -> None:
        """One metric sample of each entity at `at` (rows without content, as the outbox stores them)."""
        rows = [
            (kind, entity, at, device, session, cpu, used, (128 if kind == "device" else 8) * GIB, 20 * GIB, 100 * GIB,
             1_000_000, 500_000, 3600, state, cpus, alarms, *(DEVICE_CPU_PARTS if kind == "device" else (None, None)))
            for kind, entity, device, session, cpu, used, state, cpus, alarms in samples
        ]  # fmt: skip
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(SAMPLE_ROW, rows)

    def sample_forever(self) -> None:
        """Samples the online fleet devices and their VMs every `FLEET_SAMPLE_SECONDS` for the rest of the process (a
        failure is printed once until it changes, like `serve_forever`)."""
        last = ""
        while True:
            time.sleep(FLEET_SAMPLE_SECONDS)
            try:
                self.sample(self.fleet_samples, now())
                last = ""
            except Exception as error:  # printed; the next round tries again
                if str(error) != last:
                    print(f"volume: fleet samples failed: {error}", flush=True)
                last = str(error)

    # --- Claude subscriptions (ADR-796; decisions/KOR-35.md section 20) ---

    @staticmethod
    def reading(index: int, at: datetime) -> list[Json] | None:
        """The windows of the reading of subscription number `index`, None for one without a reading: every third is
        used up (the week at 100 %), every third lies between 8 and 99 %, the rest was never read."""
        if index % 3 == 2:
            return None
        week = 100.0 if index % 3 == 0 else float(8 + index * 13 % 92)
        hours = 100.0 if index % 9 == 0 else float(index * 29 % 97)
        return [
            {"window": "five_hour", "used_percent": hours, "resets_at": format_time(at + timedelta(hours=2)),
             "severity": None},
            {"window": "seven_day", "used_percent": week, "resets_at": format_time(at + timedelta(days=3)),
             "severity": None},
        ]  # fmt: skip

    def subscriptions(self, user_id: str) -> Json:
        """What the subscriptions of the joined user need at volume (module docstring), once per user: in the order of
        their IDs (the order the user's client wrote them in) every third record is used up, every third partly used,
        every sixth has no reading but usage and every sixth is unused; `subscription_sessions` sessions of the user
        and of `subscription_people` members used them in the running five hours and week; the founder shares
        `founder_subscriptions` of its own with the volume org, which the user's sessions used as well (beside the
        `shared_subscriptions` of the members from `seed`, rows without content that nobody used: ADR-788)."""
        org, device = self.org, self.device
        if org is None or device is None:
            raise RuntimeError("the volume data set is not seeded")
        counts = self.sizes()
        at = now()
        with self.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            own = [
                row[0]
                for row in connection.execute(
                    "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = %s AND NOT is_primary ORDER BY id",
                    (user_id, SUBSCRIPTION),
                )
            ]
            seeded = connection.execute(
                "SELECT 1 FROM hub.subscription_usage WHERE owner_id = %s LIMIT 1", (user_id,)
            ).fetchone()
            if seeded is not None:
                return {"own": len(own), "repeated": True}
            for index, record in enumerate(own):
                windows = self.reading(index, at)
                if windows is not None:
                    subscription_store.store_reading(
                        connection, subscription=record, owner=UUID(user_id), windows=windows, fetched_at=at,
                        device=UUID(device.id), whole_at=at,
                    )  # fmt: skip
            shared = self.founder_subscriptions(connection, counts["founder_subscriptions"], at)
            for owner in (user_id, org.founder.id):
                connection.execute(UNREAD, (owner,))
            people = [
                user_id,
                *(
                    str(row[0])
                    for row in connection.execute(
                        "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'user'"
                        " AND removed_seq IS NULL AND principal_id <> ALL(%s::uuid[]) ORDER BY principal_id LIMIT %s",
                        (org.id, [user_id, org.founder.id], counts["subscription_people"]),
                    )
                ),
            ]
            tasks = [
                row[0]
                for row in connection.execute(
                    "SELECT id FROM hub.task WHERE wg_id = %s ORDER BY created_at, id LIMIT %s",
                    (org.wg, counts["subscription_sessions"]),
                )
            ]
            # every record but the unused ones (every sixth), then the founder's: the user alone used those
            used = [record for index, record in enumerate(own) if index % 6 != 5]
            sessions = []
            usage = []
            for number, task in enumerate(tasks if used or shared else []):
                mine = number % 10 == 9 and bool(shared)
                record = shared[number % len(shared)] if mine or not used else used[number % len(used)]
                person = user_id if mine or not used else people[(number // len(used) + number) % len(people)]
                session = str(uuid7())
                sessions.append((session, task, org.id, org.wg, person, at))
                for slot in (
                    slot_of(at - timedelta(minutes=10 + number * 7 % 160)),
                    slot_of(at - timedelta(days=1 + number % 3, minutes=number)),
                ):
                    usage.append(
                        {
                            "person": person,
                            "slot": slot,
                            "session": session,
                            "subscription": record,
                            "requests": 3 + number % 40,
                            "input_tokens": 1_000 + number * 911 % 90_000,
                            "output_tokens": 200 + number * 173 % 9_000,
                            "cache_read_tokens": number * 4_099 % 400_000,
                            "cache_write_tokens": number * 631 % 20_000,
                        }
                    )
            # ended main sessions of old tasks (rows without content, as `seed_people` of the device double)
            cursor.executemany(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
                " VALUES (%s, %s, %s, %s, %s, 0, 'idle', %s)",
                sessions,
            )
            cursor.executemany(USAGE_UPSERT, usage)
            limited = self.limits(cursor, own[:1], [row[0] for row in sessions], counts["subscription_limits"], at)
        return {
            "own": len(own),
            "shared": len(shared),
            "sessions": len(sessions),
            "people": len(people),
            "limits": limited,
        }

    LIMIT_KINDS = (
        ("blocked", "401"),
        ("deferred", "429"),
        ("exhausted", "429"),
        ("refused_model", "model_not_in_plan"),
    )
    """The limits of the data set with the status of the observation that made each (`agent_hub.models.limits`)."""

    def limits(self, cursor: Any, records: Sequence[UUID], sessions: Sequence[str], count: int, at: datetime) -> int:
        """`count` limits of the first of `records` made by the sessions in turn, one a minute back from `at`, each with
        the observation that made it - as `agent_hub.models.limits.observe` keeps them (rows without content) - and
        every fifth a refusal of the runner's own check without one; the older half ended. The number made."""
        assert self.org is not None
        assert self.device is not None
        if not records or not sessions:
            return 0
        record, org, device = str(records[0]), self.org.id, self.device.id
        limited, observed = [], []
        for index in range(count):
            made, session = at - timedelta(minutes=index + 1), sessions[index % len(sessions)]
            kind, status = ("runner_refused", None) if index % 5 == 4 else self.LIMIT_KINDS[index % 4]
            until = None if kind == "blocked" else made + timedelta(minutes=5)
            ended = made + timedelta(minutes=2) if index >= count // 2 and kind == "blocked" else None
            model = "model-x" if kind == "refused_model" else None
            limited.append(
                (str(uuid7()), record, kind, model, "1", made, until, ended, org, session, device, made,
                 "unreadable" if status is None else None)
            )  # fmt: skip
            if status is not None:
                observed.append((str(uuid7()), session, 1, org, device, record, status, model, kind, made, made))
        cursor.executemany(
            "INSERT INTO hub.access_limit (id, access_key, kind, model, identity, at, until, ended_at, org_id,"
            " session_id, device_id, created_at, reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            limited,
        )
        cursor.executemany(
            "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model,"
            " effect, at, received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            observed,
        )
        return count

    def measured(self, owner_id: str) -> Json:
        """`{"records": n}`: the subscriptions of the owner that got the outcome of a measurement now (`UNREAD`)."""
        with self.pool.connection() as connection, connection.transaction():
            return {"records": connection.execute(UNREAD, (owner_id,)).rowcount}

    def founder_subscriptions(self, connection: Connection, count: int, at: datetime) -> list[UUID]:
        """`count` subscriptions of the founder shared with the volume org, with their readings (once: the founder's
        credential key lives only in this call): the founder's first `CK` epoch with its self-wrap through the hub's
        rotation, each record sealed under it and signed by the founder (`put_identity`) with the address of its
        account (`Given`, ADR-1892 section 6e), the mirror of its use (`set_use`), the address sealed for the members
        of the volume org and its reading (`store_reading`). The joined user sees them as subscriptions of another
        owner."""
        org, device = self.org, self.device
        assert org is not None
        assert device is not None
        founder = org.founder
        owner = UUID(founder.id)
        if count == 0 or cred_epoch(connection, founder.id) is not None:
            return []
        author = credential_records.Author(owner, "user", founder.identity.sig_public())
        key = secrets.token_bytes(32)
        sealed = wrap_format.wrap_key(
            founder.identity.kem_public(), scope="cred", scope_id=founder.id, epoch=1, recipient=founder.id, key=key
        )
        signature = wrap_format.sign_wrap(
            founder.identity.sig, scope="cred", scope_id=founder.id, epoch=1, recipient=founder.id, wrap=sealed
        )
        wrap = {
            "scope": "cred", "scope_id": founder.id, "epoch": 1, "recipient_id": founder.id, "wrap": sealed,
            "sig": signature,
        }  # fmt: skip
        credential_records.rotate(
            connection, owner=author, epoch=1, wraps=[wrap], records=[], now=at, root_key=self.root_key
        )
        found = []
        for index in range(count):
            email = f"shared-seat-{index + 1}@example.com"
            body = {
                "token": "volume-token-not-real",
                "email": email,
                "kind": "setup_token",
                "name": f"Shared subscription {index + 1:02d}",
                "use": {"pool": False, "orgs": [org.id]},
            }
            header = credential_format.new_header(
                id=str(uuid7()), owner=founder.id, kind=SUBSCRIPTION, version=1, epoch=1, author=founder.id,
                ts=format_time(at),
            )  # fmt: skip
            record = credential_format.seal_credential(
                key, header, json.dumps(body, separators=(",", ":")).encode(), founder.identity.sig
            )
            record_id = UUID(str(header["id"]))
            own = address_format.seal_owner_address(
                key, owner_id=founder.id, epoch=1, record_id=str(record_id), email=email
            )
            credential_records.put_identity(
                connection, owner=credential_records.Owner(owner, credential_records.USER), record_id=record_id,
                record=record, expected_version=0, author=author, now=at, root_key=self.root_key, kind=SUBSCRIPTION,
                given=Given(address=(1, own)),
            )  # fmt: skip
            subscription_store.set_use(connection, record_id, owner, pool=False, orgs=[org.id], now=at)
            shown = address_format.seal_address(
                org.keys["org", org.id, 1], org_id=org.id, epoch=1, record_id=str(record_id), email=email
            )
            connection.execute(
                "INSERT INTO hub.subscription_address"
                " (record_id, org_id, epoch, sealed, reason, author_id, written_at, record_version)"
                " VALUES (%s, %s, 1, %s, 'written', %s, %s, 1)",
                (record_id, org.id, shown, owner, at),
            )
            windows = self.reading(index, at)
            if windows is not None:
                subscription_store.store_reading(
                    connection, subscription=record_id, owner=owner, windows=windows, fetched_at=at,
                    device=UUID(device.id), whole_at=at,
                )  # fmt: skip
            found.append(record_id)
        return found

    def live_count(self) -> Json:
        """`{"written": n}`: live events stored and announced since the hub started."""
        with self.lock:
            return {"written": self.live_written}

    def live_load(self, seconds: float, rate: int) -> Json:
        """Session events of the live sessions for `seconds`, about `rate` per second (background thread)."""
        if self.org is None or self.device is None or not self.live:
            raise RuntimeError("the volume data set is not seeded")
        threading.Thread(target=self._live, args=(seconds, rate), daemon=True).start()
        return {"sessions": len(self.live)}

    def _live(self, seconds: float, rate: int) -> None:
        assert self.org is not None
        assert self.device is not None
        org, device = self.org, self.device
        tick = 0.25
        per_tick = max(1, round(rate * tick))
        deadline = time.monotonic() + seconds
        index = 0
        while time.monotonic() < deadline:
            began = time.monotonic()
            events = []
            for _ in range(per_tick):
                task, session = self.live[index % len(self.live)]
                body = {"message_id": f"live{index}", "role": "assistant", "turn": 1, "text": f"Live output {index}"}
                events.append(org.seal(device, "session.output", body, task=task, session=session))
                index += 1
            try:
                self.store(device, events, live=True)
                with self.lock:
                    self.live_written += len(events)
            except Exception as error:  # printed; the spec measures what arrived
                print(f"volume: live load failed: {error}", flush=True)
                return
            time.sleep(max(0.0, tick - (time.monotonic() - began)))
