"""U-HUB-bounds (ADR-086 section 2, KOR-35): no `GET` route of the hub answers without a bound.

Every `GET` route of the app - as the app discovers them, so a later package's route is checked here as well - needs
an entry in `BOUNDS`:

- `paged`: the caller pages with a cursor and a `limit` of the contract (`after`, `before` or `cursor`; the request
  schema of `contracts/api/INDEX.json` declares `limit`);
- `capped:<n>`: the answer holds at most n items of its largest list;
- `structural:<reason>`: the size follows from the structure (one object, a closed list, key material or the
  membership that must stay complete, an administrative set) - the reason is part of the entry.

A new `GET` route without an entry, or an entry without a route, fails. Routes outside `/v1/` are the static files and
pages of the web client (`agent_hub.static_routes`) and the download area (`agent_hub.downloads.routes`, ADR-074
section 7), whose routes need an entry in `FILES`.
"""

from __future__ import annotations

import json
import re

from fastapi.routing import APIRoute
from starlette.routing import BaseRoute

from agent_hub.http.routing import API_PREFIX, HubRouter, route_spec
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.conftest import HubHarness

KEYS = "structural: key material, complete by design (a cut would lose keys; ADR-086 section 2)"
ONE = "structural: one object"
BOUNDS: dict[str, str] = {
    "/v1/agent-pairings/{pairing_id}": ONE,
    "/v1/agent/handover": "structural: the handover of one remote pairing",
    "/v1/agent/me": ONE,
    "/v1/community": "structural: the user's own community state (epoch, wrap, request, limits)",
    "/v1/community/messages": "paged",
    "/v1/community/moderators": "structural: the moderators the platform root granted (administrative set)",
    "/v1/community/mutes": "paged",
    "/v1/community/requests": "capped:100",
    "/v1/config": "structural: the hub configuration",
    "/v1/device-requests/{id}": "structural: one request and its responses until it ends (15 min)",
    "/v1/device/contexts/{object}": "structural: one manifest",
    "/v1/device/pr-links/{wg}/{epoch}/{tag}": ONE,
    # ADR-608: at most ASSIGNED_MAX (500) links and NOTICES_MAX (50) notices (agent_hub.contexts.watch)
    "/v1/device/pr-watch": "capped:500",
    "/v1/device/contexts/{object}/chunks/{index}": "structural: one chunk (at most CHUNK_CT_BYTES)",
    # ATT-01, ADR-109 section 3
    "/v1/device/attachments/{object}/chunks/{index}": "structural: one chunk of an attachment (at most 1 MiB + 28 B)",
    "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}": (
        "structural: one chunk of an attachment (at most 1 MiB + 28 B)"
    ),
    "/v1/device/credentials/{owner}/{kind}": ONE,
    "/v1/device/model-credentials/{owner}/{kind}": ONE,
    "/v1/device/github-identities": (
        "structural: the GitHub accounts of one owner, each one connected explicitly (an own one by a sign-in at"
        " GitHub, a company one by an admin: the organization's GitHub App registered with the agent tool, ADR-681, or"
        " the operator's account; administrative set, complete by design: the device needs every one of them)"
    ),
    "/v1/device/github-identities/{id}": ONE,
    # ADR-1050: the direct messages of one organization, `before` and `limit` of the contract
    "/v1/direct-messages": "paged",
    "/v1/direct-messages/conversations": "paged",
    "/v1/direct-messages/{id}": ONE,
    # `credentials.records.MAX_SUBSCRIPTIONS` and an organization's primary one of the second program (ADR-1882)
    "/v1/device/subscriptions": "capped:201",
    "/v1/device/subscriptions/{id}": ONE,
    "/v1/device/subscription-addresses": (
        "structural: one entry per subscription of one owner (at most 200,"
        " agent_hub.credentials.records.MAX_SUBSCRIPTIONS)"
    ),
    # ADR-849 sections 3.5 and 4: the deploy targets of a workgroup and the mailbox of one, `limit` at most 50
    "/v1/workgroups/{wg}/deploy-targets": "paged",
    "/v1/deploy-targets/{id}": ONE,
    "/v1/deploy-targets/{id}/entries": "paged",
    # ADR-849 section 7: the caller's open deploy requests of an organization, `before` and `limit` (1 to 100)
    "/v1/orgs/{org}/deploy-attention": "paged",
    "/v1/vault/items": "paged",  # ADR-904 S1a: always paged, no cap (KONZEPT A5)
    "/v1/vault/items/{id}": ONE,
    "/v1/device/mailboxes": "capped:200",  # KOR-74, ADR-099 section 2
    "/v1/device/personal-rules/{owner}": ONE,  # ADR-478 section 3: the owner's record of one workgroup
    # ADR-1035: at most 50 watched repositories per organization (`repos.store.WATCH_MAX`), their open pull requests
    # (one repository's with `pulls=1`, at most 500 per report of the removed reader) or at most 1000 changes
    # (`CHANGES_MAX`, `more`)
    "/v1/orgs/{org}/repo-watches": "capped:50",
    "/v1/orgs/{org}/repo-overview": "capped:1000",
    # ADR-2852: a page of `agent_hub.measuring.read.PAGE` (10) runs with its `next_before`, one of as many nights
    # without a run with its `next_nights_before`, at most `renewal.SHOWN` (10) rows given up with their `total`, and
    # the measured ones of the listed core repositories (a closed list of the repository)
    "/v1/orgs/{org}/measuring-runs": "capped:100",
    # ADR-1137 section 7: the listed core repositories of `core_repos.json` (a closed list of the document), at most
    # 1000 pull requests or changes per page (`agent_hub.pulls.read.PULLS_MAX`, `CHANGES_MAX`, `more`, `next`), one
    # pull request with the checks of one head and its review comments
    "/v1/orgs/{org}/pulls/summary": "structural: the listed core repositories of docs/a38.md (a closed list)",
    "/v1/orgs/{org}/pulls": "capped:1000",
    "/v1/orgs/{org}/pulls/changes": "capped:1000",
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}": ONE,
    # pull request records: `before` and `limit` (at most `records.lists.PAGE`, 50); the findings of one record by
    # `after` and `limit` (at most `records.lists.MAX_FINDINGS`, 50)
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/records": "paged",
    # ADR-2925: a page of `records.notes.PAGE` (50) notes of tasks with its `next`
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/notes": "capped:50",
    # the to-dos of a pull request: a page of `records.lists.PAGE` (50) to-dos with its `next`; those of a task:
    # `after` and `limit`, at most the same page (#2825)
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos": "capped:50",
    "/v1/tasks/{task}/todos": "paged",
    # ADR-2778: a page of the open assignments of a repository's ignored entries (`tasks.repairs.PAGE`) with its `next`
    "/v1/orgs/{org}/repairs/{owner}/{name}": "capped:200",
    # ADR-2895: the ten ignored entries that count again first; a page of 100 rows of the lists with its `next`
    "/v1/orgs/{org}/github/{owner}": "capped:10",
    "/v1/orgs/{org}/github/{owner}/entries": "capped:100",
    # the two reviews of one release pull request and at most `release.review_page.START_IN_MAX` workgroups
    "/v1/orgs/{org}/release-reviews": "capped:10",
    "/v1/me/attention/organizations": "paged",  # LISTS-ELSEWHERE: `before` and `limit` (1 to 10)
    "/v1/me/release-reviews": "paged",  # LISTS-RELEASE-REVIEWS: `part`, `before` and `limit` (1 to 10)
    # ADR-3726: the five acts on one pull request and the newest `personacts.store.SHOWN` (10) acts
    "/v1/orgs/{org}/person-acts": "capped:10",
    "/v1/orgs/{org}/person-acts/{act}": ONE,
    "/v1/orgs/{org}/records/{record}/findings": "paged",
    # ADR-1516: the organization's one setting of at most `pulls.overview.MAX_REPOS` (50) repositories
    "/v1/orgs/{org}/pull-overview": "capped:50",
    # ADR-1153, amendment of 2026-12-26: at most `automerge.mergerules.STORED_MAX` rules (`RULES_MAX` an admin saves and
    # `SEEDED_MAX` the migrations seeded, ADR-3826) and `REPOS_MAX` repositories
    "/v1/orgs/{org}/merge-rules": "capped:110",
    # ADR-695, addendum of 2026-12-28: at most `automerge.owners.OWNERS_MAX` persons
    "/v1/orgs/{org}/merge-owners": "capped:100",
    # ADR-1153, amendment of 2026-12-30: the release of one pull request and of one task to merge after Review 1
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release": ONE,
    "/v1/tasks/{task}/merge-release": ONE,
    # ADR-3800, amendment of 2026-12-29: at most `workflowruns.releasebranches.NAMES_MAX` names
    "/v1/orgs/{org}/release-branches": "capped:10",
    # ADR-4518: one count per repository of the page, those of the setting and the others the hub reads (the contract)
    "/v1/orgs/{org}/pulls/open-counts": "capped:500",
    # ADR-4518: a page of `pulls.states.STATES_MAX` (100) open pull requests with its `next`, and on the first page the
    # repositories (the contract)
    "/v1/orgs/{org}/pulls/states": "capped:500",
    # the owner's decision of 2026-12-19: a page of one repository's open pull requests (`overview.OPEN_LIST_MAX`)
    "/v1/orgs/{org}/pulls/open-list": "capped:50",
    # ADR-1516 section 10: a page of every open pull request of the setting's repositories, `after` and `limit` (at most
    # `every.OPEN_ALL_MAX`, 50)
    "/v1/orgs/{org}/pulls/open-all": "paged",
    # ADR-1516 sections 8 and 17: one point per slot of 30 minutes of a window of at most 30 days (`pulls.history`,
    # `pulls.course`), and the page's total as the last one
    "/v1/orgs/{org}/pulls/open-history": "capped:1441",
    # ADR-1035 amendment 1: the caller's own ignored pull requests, `pulls.ignores.IGNORE_MAX` per person and org
    "/v1/orgs/{org}/pulls/ignores": "capped:500",
    # ADR-1088 section 13: one `auto_fix` per named pull request, 1 to 50 named (`agent_hub.autofix.routes.PULLS_MAX`)
    "/v1/orgs/{org}/pulls/auto-fix": "capped:50",
    # ADR-1088 section 13: the open orders of the device's sessions, the query's LIMIT 100 (`autofix.delivery`)
    "/v1/device/fix-orders": "capped:100",
    # the open starts of checks of the device's workgroups, `cistart.store.DEVICE_SHOWN` (20, one socket line)
    "/v1/device/ci-starts": "capped:20",
    # the starts of checks of one pull request, `before` and `limit` (at most `cistart.store.SHOWN_MAX`, 50)
    "/v1/workgroups/{wg}/ci-starts": "paged",
    # the newest `workflowruns.store.SHOWN` (30) kept runs of one repository, `cut` when older ones are left out
    "/v1/orgs/{org}/workflow-runs": "capped:30",
    "/v1/orgs/{org}/workflow-run-requests/{request}": ONE,
    # ADR-2020 section 4 (ML-03): the device's queued orders, at most `agent_hub.launcher.orders.QUEUE_MAX` (32)
    "/v1/device/launcher/orders": "capped:32",
    # ADR-1821 section 14: the device's one open update, at most `release.update.SIGNATURES` (16) approvals
    "/v1/device/release-update": "capped:16",
    # ML-06, first part: the device's recent links, one per work VM, at most `agent_hub.guestlink.store.LINKS_MAX` (128)
    "/v1/device/guest-links": "capped:128",
    # ADR-2020 D-2020-8 (ML-05): the current and previous image of each kind and the 16 newest retired ones
    # (`agent_hub.images.store.KEPT`, `RETIRED_LISTED`), and the live builds of the device and of the executor, each at
    # most `LISTED_BUILDS`
    "/v1/device/images": "capped:256",
    # ML-05: the newest builds and images, `agent_hub.images.store.LIST_LIMIT` (50) of each
    "/v1/platform/images": "capped:50",
    # ADR-1316 P4: the open notices of the device's sessions, cut at `agent_hub.monitorops.notices.LIST_MAX`
    "/v1/device/notices": "capped:100",
    # pull request records: the local CI records of one head, at most `records.device_local_ci.MAX_RUNS` (20)
    "/v1/device/core-local-ci/{owner}/{name}/{number}": "capped:20",
    # ADR-1137 section 6 and ADR-1316 D-2: the listed core repositories of the one core organization and the
    # repositories its installation reaches, at most `agent_hub.pulls.tasks.DEVICE_LIST_MAX` (`pulls.tasks.device_list`)
    "/v1/device/core-repos": "capped:1000",
    "/v1/device/core-pulls/{owner}/{name}/{number}": ONE,  # ADR-1417 addendum of 2026-12-21 (`pulls.device_pull`)
    "/v1/device/core-writer/{owner}/{name}": ONE,  # HOT-33 addendum of 2026-12-31 (`pulls.device_writer`)
    # ADR-2032 S9b and S9c: one pull request; pages of its comments and reviews (`ghmirror.sessionread.PAGE`, 100)
    "/v1/device/github-mirror/{owner}/{name}/pulls/{number}": ONE,
    "/v1/device/github-mirror/{owner}/{name}/issues/{number}/comments": "capped:100",
    "/v1/device/github-mirror/{owner}/{name}/pulls/{number}/reviews": "capped:100",
    # ADR-2032 S9d and S9e: a head with more checks than `ghmirror.ci.MAX_ROWS` is not answered; the newest runs
    # (`ghmirror.sessionchecks.RUNS_SHOWN`)
    "/v1/device/github-mirror/{owner}/{name}/checks": "capped:300",
    "/v1/device/github-mirror/{owner}/{name}/ci-reports": "capped:200",
    # ADR-2032 S9b: a page of open pull requests, at most GitHub's own largest (`ghmirror.sessionlist.PER_PAGE_MAX`)
    "/v1/device/github-mirror/{owner}/{name}/pulls": "capped:100",
    "/v1/device/github-mirror/{owner}/{name}/actions/runs": "capped:20",
    "/v1/device/moved-target-rule": "structural: the fixed text rule of the release (`movedtarget.rule.RULE`)",
    "/v1/device/core-reviews/{owner}/{name}/{head}": ONE,  # pull request records (`pulls.device_reviews`)
    "/v1/device/github-events": "capped:500",  # ADR-798 A1.3: a page of deliveries after a seq, `more` for the next
    "/v1/device/logs": "paged",
    "/v1/workgroups/{wg}/logs": "paged",  # ADR-775: the record of the log queries of a workgroup
    "/v1/device/platform-log": "paged",
    "/v1/device/pull": "paged",
    "/v1/device/requests/{id}": ONE,
    "/v1/device/early-stop-rule": "structural: the fixed text rule of the release (`earlystop.rule.RULE`)",
    "/v1/device/sessions/{session}/orchestrator": "structural: one session's owner, request and newest pairing",
    "/v1/device/state": "structural: the device's assignments, sessions and VMs, bounded by its capacity",
    "/v1/device/tasks/{task}": "capped:100",
    # ADR-080 clarification of 2026-12-16: the task's ci.check events, `before` and `limit` of the contract
    "/v1/device/tasks/{task}/ci": "paged",
    # ADR-940 section 8 (P2): one sealed check version (at most agent_guest.monitor.SCRIPT_MAX, 256 KiB, before
    # sealing) and one run's sealed result and state (agent_hub.monitor.routes.REPORT_BODY_MAX bounds what was stored)
    "/v1/device/tasks/{task}/monitor/check/{version}": ONE,
    "/v1/device/tasks/{task}/monitor/runs/{run}/sealed": ONE,
    "/v1/device/workgroups/{wg}/tasks": "paged",
    # KOR-53 (ADR-097 section 4): the analysis reads of one workgroup; `group_by` answers at most 200 groups
    "/v1/device/workgroups/{wg}/usage": "paged",
    "/v1/device/workgroups/{wg}/audit": "paged",
    "/v1/device/workgroups/{wg}/operations": "paged",
    "/v1/device/workgroups/{wg}/metrics": "capped:1000",
    "/v1/device/wraps": KEYS,
    # ADR-470: the platform key - certificates and wraps are key material; the sealed credential keys come in pages of
    # at most 500 with `next_after`
    "/v1/platform/key": KEYS,
    "/v1/device/platform-key": "capped:500",
    # ADR-538: the central certificates - one per central executor, complete by design like the certificates above
    "/v1/platform/central": KEYS,
    # ADR-538 section 5: the newest version of every central secret, each stored by the operator (root) one by one
    "/v1/platform/central-secrets": "structural: the operator's central secrets, metadata only (administrative set)",
    "/v1/device/central-secrets": (
        "structural: the newest version of each central secret sealed to the asking central executor (administrative"
        " set of the operator)"
    ),
    # ADR-538 section 4c: the newest version of every build rule, each signed by the platform root one by one
    "/v1/platform/build-rules": "structural: the operator's build rules, each signed by the root (administrative set)",
    "/v1/github-identities/{id}": ONE,
    "/v1/subscriptions/{id}": ONE,
    # SUB-LIMITS: a page of refusals.PAGE limits, with `limit` at most 200, the older ones with `next_cursor`
    "/v1/subscriptions/{id}/limits": "capped:200",
    "/v1/mailboxes/{id}": ONE,
    "/v1/personal-rules/{id}": ONE,
    "/v1/modes": "structural: the catalogue of working modes, fixed by the contract (at most 64 entries, ADR-098)",
    # ADR-1085: the public price list - one offer per size of the class sold (`vm_size.SOLD`, `maxItems` 5 of the
    # contract) and one estimate for at most `AGENTS_MAX` agents (`agent_hub.offers.routes`)
    "/v1/public/vm-offers": (
        "structural: one offer per VM size of the class sold (closed list, at most 5) and one estimate"
    ),
    "/v1/workgroups/{wg}/agent-profiles": (
        "structural: the built-in roles and the own profiles of one organization and workgroup, each created by an"
        " explicit change of a writer or an admin (administrative set)"
    ),
    "/v1/health": ONE,
    # 200: at most the 2 reasons space_unknown and space_low; the 503 detail: at most the 9 reasons of its closed list
    "/v1/health/backup": "structural: one object (at most 2 reasons in the 200 body, at most 9 in the 503 detail)",
    # one line per pair of the hub's fixed words of cause and blocker (`agent_hub.health.subscriptions`)
    "/v1/health/subscriptions": "structural: one object (one count per cause and blocker of the hub's fixed words)",
    "/v1/me": "structural: the user's memberships and passkeys (administrative actions)",
    "/v1/me/passkeys": "paged",  # contracts/changes/LISTS-ADMIN.md
    "/v1/orgs/{org}/members/count": ONE,  # contracts/changes/LISTS-ADMIN.md
    "/v1/orgs/{org}/access/{user}/entries": "paged",  # contracts/changes/LISTS-ADMIN.md
    "/v1/me/agents": (
        "structural: the user's agents (each one a confirmed pairing); with `state`, `before` or `limit` one page"
        " (contracts/changes/LISTS-ACCOUNT.md)"
    ),
    # HOME-TOTALS: one entry per membership, complete like the memberships of `GET /v1/me`
    "/v1/me/attention/summary": "structural: one summary per org of the user's memberships and their sums",
    "/v1/me/open-steps": "paged",  # ADR-2911: `before` and `limit` (1 to 100)
    "/v1/me/tasks/counts": "structural: seven counters and a total of the dashboard over the user's orgs (ADR-108)",
    "/v1/me/audit": "paged",
    "/v1/me/bundles/recovery": ONE,
    # ADR-904 stage S4a: the user's switch of the laptop bridge and one release per workgroup it was ever released to
    "/v1/me/host": "structural: one switch and at most one release per workgroup of the user's private organization",
    # ADR-904 stages S2a/S2b: the held sends waiting for the caller's decision, newest first
    "/v1/me/vault-confirmations": "capped:100",  # agent_hub.vault.hold.MAX_CONFIRMATIONS, the query's LIMIT
    # ADR-1750 G1: the caller's open step confirmations, `cut` beyond agent_hub.stepconfirm.person.LIST_LIMIT; with
    # `before` or `limit` a page of at most 200 (contracts/changes/LISTS-ADMIN.md)
    "/v1/me/step-confirmations": "capped:200",
    # the leads and the watched tasks, each `cut` beyond agent_hub.orchestration.store.LIST_LIMIT
    "/v1/me/orchestration": "capped:500",
    "/v1/me/orchestration/passes": ONE,
    "/v1/me/credentials": "structural: one record per credential kind (closed list)",
    "/v1/me/credentials/{kind}": ONE,
    # ADR-1027: one record per model credential kind (closed list) and every valid central executor
    "/v1/me/model-credentials": (
        "structural: one record per model credential kind (closed list) and the valid central executors a record is"
        " sealed to (administrative set, complete by design: a record is sealed to every one of them)"
    ),
    "/v1/me/devices": "structural: the devices assigned to the user's workgroups (administrative assignments)",
    "/v1/me/github-identities": (
        "structural: the GitHub accounts, each one connected explicitly (own ones by a sign-in at GitHub; company ones"
        " of the user's organizations by an admin: the organization's GitHub App registered with the agent tool,"
        " ADR-681, or the operator's account; administrative set), and the defaults admins or writers set"
    ),
    "/v1/me/invitees": "capped:1000",
    "/v1/me/quotas": "structural: one row per quota window",
    "/v1/me/subscriptions": (
        "structural: the own subscriptions (at most 200, agent_hub.credentials.records.MAX_SUBSCRIPTIONS; with"
        " `list=one` those of both providers, at most 401, PR-3381) and every"
        " subscription of another owner the caller's sessions may use - never cut, what a session may be placed on is"
        " shown (ADR-788 section 2 l) -, complete by design like the membership: it grows only with the releases of"
        " the members of the caller's organizations, each an explicit act of its owner (the hub logs a caller above"
        " the 5000 one answer holds, shared.SHARED_ANSWER), each with at most 100 sessions under `tasks` (MAX_SESSIONS)"
    ),
    "/v1/me/subscriptions/usage": (
        "structural: one entry per own subscription (at most 200) and per other person's subscription the caller used,"
        " one row per person, over a span of at most 92 days"
    ),
    "/v1/me/subscriptions/usage/hours": (
        "structural: one row per hour of a span of at most 92 days (at most 2209, SUB-HOURS), numbers only"
    ),
    # WS-HOURS (ADR-896 section 8), agent_hub.subscriptions.tokens.answer
    "/v1/orgs/{org}/usage/hours": (
        "structural: one row per hour of a span of at most 92 days (at most 2209), one line per person of the"
        " organization who used it in the span (the membership, complete by design like /v1/orgs/{org}) and per access"
        " kind (closed list), each line the numbers of those hours"
    ),
    # contract change CACHE-LIFETIME, agent_hub.subscriptions.cache.of_org: ORG_ROWS_MAX rows, then `complete` false
    "/v1/orgs/{org}/usage/cache": "capped:2000",
    "/v1/me/subscriptions/summary": (
        "structural: per own subscription (at most 200 per provider) and per subscription of another owner the caller's"
        " sessions may use (every one, as `shared` of /v1/me/subscriptions, ADR-788) its figure,"
        " the totals per category and provider,"
        " the preview's points and at most 400 steps of the course, figures only (SUB-SUMMARY)"
    ),
    # agent_hub.credentials.records.MAX_MAILBOXES; paged by `before` and `limit` (contracts/changes/LISTS-ACCOUNT.md)
    "/v1/me/mailboxes": "capped:200",
    "/v1/me/personal-rules": "capped:200",  # agent_hub.credentials.records.MAX_PERSONAL_RULES (ADR-478)
    "/v1/me/push-subscriptions": "capped:20",  # agent_hub.push.store.PER_USER (ADR-456)
    "/v1/me/approval-passkeys": "paged",  # `after` and `limit`, both kinds together (ADR-849 section 5)
    "/v1/push/key": ONE,
    "/v1/me/orchestrator": ONE,  # the user's one hosted orchestrator (ADR-763)
    "/v1/me/telegram": "structural: the status of the user's one Telegram bot (metadata of one record)",
    "/v1/monitoring/overview": "capped:2000",  # with `part=unassigned` a page (`before`, `limit` at most 200)
    "/v1/tasks/{task}/logs/{object}": "structural: the metadata of one stored log object",
    "/v1/tasks/{task}/logs/{object}/chunks/{index}": "structural: one chunk of a log object (bounded size)",
    # ADR-641: one entry per model and per withheld model of the platform's model catalog
    "/v1/orgs/{org}/models": "structural: the models and withheld models of the configured model catalog (closed list)",
    "/v1/orgs/{org}/quotas": "structural: own and operator subscriptions (contract caps)",
    "/v1/orgs/{org}/support": "structural: one release per workgroup at most, the support roster (administrative)",
    "/v1/monitoring/series": "capped:20000",
    "/v1/monitoring/job": "capped:4320",  # JOB-TIMELINE: the points of one job's timeline (folded by the helper)
    # 08-monitoring.md section 6.3: devices x steps - at most the devices of the device list (DEVICES_MAX, 10 000)
    # times their points, which only DEVICE_LINES (3) devices carry (`device_points`), so at most 3 x 360 device
    # points beside the 2 x 360 of the total and the available devices; the largest list is the devices
    "/v1/monitoring/capacity": "capped:10000",
    # the hours of the window (at most some 2 200 of a 90-day range, the contract's `maxItems`), each line one value per
    # hour; at most four people and the three kinds (ADR-1291)
    "/v1/monitoring/runner-hours": "capped:2200",
    # one entry per person whose sessions of the organization measured CPU in the window; everybody without `limit`
    "/v1/monitoring/runner-usage": "paged",
    "/v1/monitors": "paged",
    "/v1/tasks/{task}/monitor": ONE,  # the one monitor of a task (ADR-940)
    "/v1/tasks/{task}/glance": "capped:100",  # the task at a glance: at most 100 pull requests (TASK-GLANCE)
    "/v1/notifications": "paged",
    "/v1/operations/{id}": "capped:100",
    "/v1/orgs/{org}": "structural: the membership and the workgroups, complete by design (ADR-086 section 2)",
    "/v1/orgs/{org}/attention": "paged",
    # at most 50 named members (`agent_hub.events.chosen`), or
    # ADR-1811: a page of members after `after` (`limit` at most agent_hub.orgs.access.PAGE_MAX, 200), the stored totals
    "/v1/orgs/{org}/access": "paged",
    "/v1/orgs/{org}/attention/summary": "structural: five counters of the org's attention categories",
    "/v1/orgs/{org}/tasks": "paged",  # `before` and `limit`; its `total` counts at most `read.ORG_TOTAL_MAX` + 1
    "/v1/orgs/{org}/tasks/counts": "structural: seven counters and a total of the org's task dashboard (ADR-108)",
    # ADR-108 section 1b: the job and the readable workgroups of the org (`agent_hub.tasks.kept.WORKGROUPS_MAX`)
    "/v1/orgs/{org}/tasks/counts/status": "capped:1000",
    "/v1/orgs/{org}/main-agents": "paged",
    "/v1/orgs/{org}/session-starts": "capped:5000",  # agent_hub.sessions.starts: 200 tasks, 5000 sessions (ADR-715)
    "/v1/orgs/{org}/people/agents": "paged",
    "/v1/orgs/{org}/audit": "paged",
    "/v1/orgs/{org}/audit/verify": "structural: a summary of the chain",
    "/v1/orgs/{org}/billing": (
        "structural: the newest 100 credit entries (credits_truncated when cut), 30 days and one row per workgroup of"
        " the org; with `limit` at most that many rows of each list, with `part` one page of one list"
        " (contracts/changes/LISTS-BILLING.md)"
    ),
    "/v1/orgs/{org}/catch-up": KEYS,
    # ADR-906 section 1 (WM-02), agent_hub.workflows.store: the stored bounds, archived objects included
    "/v1/orgs/{org}/workflows": "capped:200",  # STORED_WORKFLOWS, the query's LIMIT
    # STORED_TRANSITIONS (400) and STORED_STATUSES (100) of one workflow: the stored ones stand in every write's lists
    "/v1/orgs/{org}/workflows/{workflow}": "capped:400",
    "/v1/orgs/{org}/resolutions": "capped:100",  # STORED_RESOLUTIONS, the query's LIMIT
    "/v1/orgs/{org}/topics/work": "paged",  # `before` and `limit` (TOPICS_MAX 200)
    "/v1/orgs/{org}/topics/{topic}/work": ONE,
    # ADR-906 section 2 (WM-03), agent_hub.workitems.store: the stored bound of own types, archived ones included
    "/v1/orgs/{org}/issue-types": "capped:100",  # STORED_TYPES, the query's LIMIT
    "/v1/orgs/{org}/topics/{topic}/types": "capped:105",  # TOPIC_TYPES_MAX: one entry per built-in and stored type
    "/v1/orgs/{org}/topics/{topic}/keys/{number}": ONE,
    # ADR-906 section 3 (WM-05), agent_hub.boards: the stored bound of boards per topic, archived ones included, one
    # board with its stored columns, the view's ten columns of ten cards and ten lanes, and two paged lists
    "/v1/orgs/{org}/topics/{topic}/boards": "capped:51",  # STORED_BOARDS (the query's LIMIT) and the computed board
    "/v1/orgs/{org}/boards/{board}": "capped:50",  # STORED_COLUMNS: the columns of one board
    "/v1/orgs/{org}/boards/{board}/view": "capped:100",  # LIVE_COLUMNS columns of CARDS cards (the window's LIMIT)
    "/v1/orgs/{org}/boards/{board}/columns/{column}/cards": "paged",
    "/v1/orgs/{org}/boards/{board}/lanes": "paged",
    # ADR-906 section 4 (WM-07), agent_hub.workplan: the sprints of a board by `before` and `limit` (LIST_MAX 200); one
    # sprint; its health (three categories); the backlog: LIVE_SPRINTS sprints of SPRINT_ROWS tasks and BACKLOG_ROWS
    # tasks (the LIMITs of its statements); a part of it by `cursor` and `limit` (PAGE_MAX 200)
    "/v1/orgs/{org}/boards/{board}/sprints": "paged",
    "/v1/orgs/{org}/sprints/{sprint}": ONE,
    "/v1/orgs/{org}/sprints/{sprint}/health": "structural: the figures of one sprint per category (closed list)",
    # ADR-906 section 7 (WM-12), agent_hub.reports.view: a page of a sprint's or a topic's report holds at most
    # DAYS_PAGE (92) days, fewer for a reader of many workgroups of the scope (page_days: PROBES_MAX 4,000 probes,
    # a reader of more than WORKGROUPS_MAX 2,000 is refused 413), `from` and `next_from` page; a day of the
    # cumulative flow holds at most BANDS_MAX (34) bands - the BANDS_KEPT (33: LIVE_STATUSES 30 of a workflow and the
    # 3 default statuses) statuses with the most tasks over the page and the band `other` of the rest -, so its page
    # holds at most 92 x 34 = 3,128 bands; the velocity pages its closed sprints by `before` and `limit` (1 to 20, at
    # most PROBES_MAX divided by the reader's workgroups, over 4,000 refused 413)
    "/v1/orgs/{org}/sprints/{sprint}/reports/burndown": "capped:92",
    "/v1/orgs/{org}/sprints/{sprint}/reports/burnup": "capped:92",
    "/v1/orgs/{org}/boards/{board}/reports/velocity": "paged",
    "/v1/orgs/{org}/topics/{topic}/reports/cumulative-flow": "capped:3128",
    "/v1/orgs/{org}/topics/{topic}/reports/created-resolved": "capped:92",
    "/v1/orgs/{org}/boards/{board}/backlog": "capped:110",
    "/v1/orgs/{org}/boards/{board}/backlog/tasks": "paged",
    # ADR-1049 section 7, agent_hub.milestones.service: `cursor` and `limit` 1..50 (PAGE_MAX)
    "/v1/orgs/{org}/milestones": "paged",
    # one milestone with its live scope: PRS_MAX 100 pull requests, TASKS_MAX 100 tasks, ITEMS_MAX 50 items
    "/v1/orgs/{org}/milestones/{milestone}": "capped:100",
    # each part of a milestone by itself: `cursor` and `limit` 1..50 (PAGE_MAX)
    "/v1/orgs/{org}/milestones/{milestone}/prs": "paged",
    "/v1/orgs/{org}/milestones/{milestone}/tasks": "paged",
    "/v1/orgs/{org}/milestones/{milestone}/items": "paged",
    "/v1/tasks/{task}/transitions": "capped:30",  # one move per live target status, LIVE_STATUSES
    # inventory V39, agent_hub.workitems.follow: the one follow of the task with two counts, no list
    "/v1/tasks/{task}/follow": ONE,
    # inventory V-PR2190-b, agent_hub.workflows.moves: the one move of the topic with two counts, no list
    "/v1/orgs/{org}/topics/{topic}/workflow/move": ONE,
    # ADR-906 section 9 (WM-16a), agent_hub.watchers.store: `before` and `limit` (LIST_MAX 200)
    "/v1/tasks/{task}/watchers": "paged",
    # #2892, agent_hub.sessions.of_task: `before` and `limit` (LIST_MAX 200)
    "/v1/tasks/{task}/sessions": "paged",
    # ADR-906 section 9 (WM-16b), agent_hub.worklogs.store: `before` and `limit` (LIST_MAX 200)
    "/v1/tasks/{task}/worklogs": "paged",
    # ADR-906 section 8 (WM-14), agent_hub.automation: the catalog's fixed lists (`catalog.described`: the triggers,
    # actions and fields of the code and the three TEMPLATES); one rule; the rules of an organization, the runs of a
    # rule in one workgroup, the runs and the offers of a task by `before` and `limit` (`store.LIST_MAX`, `RUNS_MAX`,
    # `OFFERS_MAX`, 200 each, the statements' LIMIT)
    "/v1/orgs/{org}/rule-catalog": (
        "structural: the catalogs of triggers, actions and fields and the three ready rules (closed lists)"
    ),
    "/v1/orgs/{org}/rules": "paged",
    "/v1/orgs/{org}/rules/{rule}": ONE,
    "/v1/orgs/{org}/rules/{rule}/runs": "paged",
    "/v1/tasks/{task}/rule-runs": "paged",
    "/v1/tasks/{task}/offers": "paged",
    # ADR-906 section 5 (WM-09), agent_hub.dates.timeline: `cursor` and `limit` (PAGE_MAX 100), at most 1000 links
    "/v1/orgs/{org}/topics/{topic}/timeline": "paged",
    # ADR-477 section 7: the operator adds entries one by one with their source
    "/v1/orgs/{org}/market-prices": (
        "structural: the platform's market price list (administrative set); with `before` or `limit` one page of it"
        " (contracts/changes/LISTS-BILLING.md)"
    ),
    # ADR-1010: every person with people=all (agent_hub.costs.read.PEOPLE_MAX), 1000 tasks and models; with `limit` at
    # most that many rows of each list, with `part` one page of one list (contracts/changes/LISTS-COSTS.md)
    "/v1/orgs/{org}/costs": "capped:10000",
    # ADR-1010: 50 tasks a page (PAGE_MAX, after `before`), at most 1000 models (MODELS_MAX); `limit` and `part` as
    # above
    "/v1/orgs/{org}/costs/people/{user}": "capped:1000",
    # ADR-1164: every person with people=all (agent_hub.costs.read.PEOPLE_MAX), 1000 tasks, models and subscriptions;
    # `limit` and `part` as above
    "/v1/orgs/{org}/costs/value": "capped:10000",
    # ADR-1164: one price per tier, the newest tier of each subscription an admin assigned (administrative set)
    "/v1/orgs/{org}/costs/value/settings": "structural: the AI value settings (administrative set)",
    # ADR-1012: the organization's task handling, its four values
    "/v1/orgs/{org}/task-handling": ONE,
    "/v1/orgs/{org}/devices": "paged",
    "/v1/orgs/{org}/invites": "paged",
    "/v1/orgs/{org}/log": "paged",
    "/v1/platform/enrollments": "paged",
    "/v1/platform/invites": "paged",
    "/v1/platform/log": "paged",
    "/v1/support/releases": "paged",
    "/v1/platform/ui-health": "capped:10000",
    "/v1/platform/alerts": "capped:1470",  # ADR-4754: 70 rules, each with at most 20 series beside its own row
    "/v1/platform/fleet": "capped:30000",  # 10 000 devices and VMs, the orgs they name
    # ADR-3035: one point per step of the range, at most 360 (the contracts' maxItems)
    "/v1/platform/fleet/series": "capped:360",
    "/v1/platform/fleet/{device}/series": "capped:360",
    "/v1/platform/github-hooks": "capped:100",  # ADR-798 A1.2: the newest hundred hooks
    "/v1/platform/ops-sources": "capped:100",  # ADR-4755: the live sources and the newest retired ones
    # ADR-2032 S1: at most 50 hooks and the newest 50 open gaps; S3a: the mirror's outcomes by name at most 100
    # (`ghmirror.figures.MAX_DELIVERIES`), its other lists closed by the contract's enums
    "/v1/platform/github-mirror": "capped:100",
    "/v1/platform/github-budgets": "structural: one row per GitHub identity and resource the executors report",
    # ADR-1914: at most 168 hours (capacity.MAX_HOURS) of each GitHub identity and resource the executors report
    "/v1/platform/github-capacity": "structural: at most 168 hours per GitHub identity and resource",
    # ADR-1914 addendum: one identity, at most 24 hours with at most 25 endpoints, callers and tasks each
    "/v1/platform/github-capacity/breakdown": "capped:1800",
    # ADR-1914: a page of at most 16 identities (quota.PAGE) with one value in each of at most 360 steps
    "/v1/platform/github-quota": "structural: a page of at most 16 GitHub identities with 360 steps each",
    # ADR-1914: 100 kept rows a page (quota.ROWS), the next one after `after`
    "/v1/platform/github-quota/identities": "structural: a page of at most 100 GitHub identities",
    "/v1/platform/operations": "capped:500",  # ADR-4753: ops.store.LISTED_MAX, `truncated` beyond
    "/v1/platform/users/{user}": ONE,
    "/v1/platform/waiting": "capped:10000",
    "/v1/scopes/{scope_id}/events": "paged",
    "/v1/scopes/{scope_id}/removed-events": "paged",  # `before` and `limit` (owner decision of 2026-12-15)
    "/v1/sessions/{session}": "capped:1000",
    "/v1/sessions/{session}/orchestrator": "structural: one session's availability and newest pairing",
    # contract change CACHE-LIFETIME, agent_hub.subscriptions.cache.of_session: 4 gaps, 3 changes, 4 lifetimes
    "/v1/sessions/{session}/cache": "capped:48",
    "/v1/stream": "structural: the live channel, bounded per connection (4 096 frames / 8 MiB, then resync)",
    "/v1/tasks/{task}": "capped:100",
    "/v1/tasks/{task}/charges": "paged",
    "/v1/tasks/{task}/charges/people": "paged",
    # ADR-477: the breakdown holds at most 1000 sessions and 1000 work VMs; the summary covers all
    "/v1/tasks/{task}/consumption": "capped:1000",
    "/v1/tasks/{task}/consumption/sessions": "paged",
    "/v1/tasks/{task}/consumption/workvms": "paged",
    "/v1/tasks/{task}/ci-runs": "paged",  # LISTS-CI-RUNS: `before` and `limit` (1 to 20)
    "/v1/tasks/{task}/contexts": "capped:1000",
    "/v1/tasks/{task}/history": "paged",
    # #2825: the links and the queue take a cursor and a `limit` too; without one they answer up to these bounds
    "/v1/tasks/{task}/links": "capped:1000",
    "/v1/tasks/{task}/operations": "paged",
    "/v1/tasks/{task}/people": "paged",
    "/v1/tasks/{task}/queue": "capped:10000",
    "/v1/users/lookup": ONE,
    "/v1/users/{user}/identity": ONE,
    "/v1/whiteboards": "paged",
    "/v1/whiteboards/{entry}/history": "paged",
    "/v1/workgroups/{wg}": "structural: the members and devices of one workgroup (administrative actions)",
    "/v1/workgroups/{wg}/charges": "paged",
    "/v1/workgroups/{wg}/placement": "structural: the workgroup's one default device and VM",
    # ADR-695 section 10: the workgroup's one switch (`hub.auto_merge_release`, keyed by the workgroup)
    "/v1/workgroups/{wg}/auto-merge": "structural: the workgroup's one auto-merge switch and merge account",
    # ADR-1417, the owner's order of 2026-12-28: the workgroup's one row (`hub.wg_hub_leads`, keyed by the workgroup)
    "/v1/workgroups/{wg}/hub-leads": "structural: whether the hub leads the workgroup's pull requests",
    # ADR-1106: the one live booking (`hub.mac_booking_live`) with its newest HOLDERS_MAX (100) holders and at most 200
    # agents (`agent_hub.macbooking.store.agents`, LIMIT 200)
    "/v1/workgroups/{wg}/mac-booking": "capped:200",
    # ADR-1433: every open merge order (at most `automerge.orders.MAX_OPEN`, 50) and the newest `ENDED_SHOWN` (100)
    # ended ones, `cut` when older ended orders exist
    "/v1/workgroups/{wg}/merge-orders": "capped:150",
    # ADR-1660: every open merge grant (at most `merging.grants.MAX_OPEN`, 200) and the newest `ENDED_SHOWN` (100)
    # revoked ones; the newest `LIVE_SHOWN` (500) live merge requests and the newest 100 ended ones; `cut` for either;
    # pages with a parameter (`merging.pages`)
    "/v1/workgroups/{wg}/merge-grants": "paged",
    "/v1/workgroups/{wg}/merge-requests": "paged",
    # ADR-1821: the newest `release.approvals.SHOWN` (20) release requests of one pull request, each with at most two
    # approvals (`key_used` beyond one per key) and its one merge request
    "/v1/workgroups/{wg}/release-approvals": "capped:20",
    # ADR-1821 section 12: the kept facts of one pull request, at most `release.overview.SHOWN_PULLS` (200) of its pull
    # requests and `SHOWN_CHECKS` (300) of its checks; with `part` pages of one of its lists (`release.parts`)
    "/v1/workgroups/{wg}/release-overview": "paged",
    "/v1/orgs/{org}/merge-freeze": ONE,
    # ADR-1892: an organization holds at most `records.MAX_SUBSCRIPTIONS` (200) further records of each agent program,
    # its own and its pending items (`orgowned.start_transfer`), and one primary record of the second one: 401
    # addresses in one list (ADR-1882 as amended on 2026-12-24); the newest `orgowned.MAX_JOBS` (20) transfer jobs
    # without items; one job with at most `orgowned.MAX_ITEMS` (200) items; the list of the second program also names
    # the KAS login (`orgkas.listed`), 202 rows
    "/v1/orgs/{org}/subscriptions": "capped:401",
    "/v1/orgs/{org}/subscription-transfers": "capped:20",
    "/v1/orgs/{org}/subscription-transfers/{id}": "capped:200",
    # ADR-418 as amended on 2026-12-23: the organization's one KAS login (`orgkas`)
    "/v1/orgs/{org}/kas": ONE,
    # ADR-1316 D-7: the one row of the workgroup's kept merge constraints (at most 100 patterns, the settings' bound)
    "/v1/workgroups/{wg}/merge-constraints": ONE,
    # HUB-MERGE-REQUESTS.md: one pull request's tree, at most three levels of `mergepolicy.tree.WIDTH` (10) entries
    "/v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions": ONE,
    # ADR-1660, owner decision of 2026-12-18: every live merge manager (at most `merging.managers.MAX_LIVE`, 100) and
    # the newest `ENDED_SHOWN` (100) ended ones, `cut` when older ended managers exist; pages with a parameter
    "/v1/orgs/{org}/merge-managers": "paged",
    "/v1/orgs/{org}/pr-intents": "capped:200",
    "/v1/workgroups/{wg}/pr-links": "paged",
    "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}": ONE,
    # ADR-650: at most 1000 rows, 100 tasks and 200 sessions per task, each cut said with its `*truncated` flag
    "/v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}": "capped:1000",
    # ADR-930: at most PLACES_MAX (200) places, each the bounded answer of the workgroup route
    "/v1/me/pr-involvement": "capped:20000",
    "/v1/workgroups/{wg}/device-candidates": "paged",
    "/v1/workgroups/{wg}/tasks": "paged",
    "/v1/wraps": KEYS,
}
FILES: dict[str, str] = {
    "/downloads/runner/{name}": "structural: one file of a closed list of names (agent_hub.downloads.routes)",
}
"""The `GET` routes of the download area: one file each, never a list."""
OTHER_MODULES = {"agent_hub.static_routes", "agent_hub.downloads.routes"}
_BOUND_RE = re.compile(r"paged|capped:[1-9][0-9]*|structural: \S.*")
CURSORS = {"after", "before", "cursor"}


def gets(routes: list[BaseRoute]) -> tuple[set[str], set[str]]:
    """`(API paths, other paths)` of every declared `GET` route."""
    api, other = set(), set()
    for route in routes:
        spec = route_spec(route)
        if not isinstance(route, APIRoute) or spec is None or "GET" not in (route.methods or set()):
            continue
        if route.path.startswith(API_PREFIX):
            api.add(route.path)
        else:
            other.add(route.path)
            assert route.endpoint.__module__ in OTHER_MODULES, route.path
            assert route.endpoint.__module__ == "agent_hub.static_routes" or route.path in FILES, route.path
    return api, other


def test_every_get_route_has_a_bound(hub: HubHarness) -> None:
    api, other = gets(list(hub.app.router.routes))
    assert "/{rest:path}" in other
    missing = sorted(api - set(BOUNDS))
    assert missing == [], f"GET routes without a bound (ADR-086 section 2): {missing}"
    assert sorted(set(BOUNDS) - api) == []
    assert set(FILES) <= other
    for path, bound in {**BOUNDS, **FILES}.items():
        assert _BOUND_RE.fullmatch(bound), (path, bound)


def test_paged_routes_take_a_cursor_and_a_limit() -> None:
    rows = json.loads((CONTRACTS / "api" / "INDEX.json").read_text(encoding="utf-8"))["endpoints"]
    requests = {row["path"]: row["request"] for row in rows if row["method"] == "GET"}
    for path, bound in BOUNDS.items():
        if bound != "paged":
            continue
        schema = json.loads((CONTRACTS / requests[path]).read_text(encoding="utf-8"))
        names = set(schema["properties"])
        assert "limit" in names, path
        assert names & CURSORS, path


def test_a_new_route_without_a_bound_is_found() -> None:
    """The check itself: an undeclared route is reported, a static route is not an API route."""
    router = HubRouter()

    @router.get("/v1/unbounded", auth="anon", right="anon")
    async def unbounded() -> None: ...

    api, other = gets(list(router.routes))
    assert (api - set(BOUNDS), other) == ({"/v1/unbounded"}, set())
