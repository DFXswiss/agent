# Business logic in the web client: inventory and moves

Status: working basis, 2026-12-04, read at `develop` 843a3c2. Owner's decision [E-58](KONZEPT.md#e-58) (2026-12-04): a
business figure, state or rule is computed once, by the hub, and served on a route; the web client shows it, and the agent tool
(`src/agent_platform`) prints the same field. Neither client computes it a second time.

Paths: `web/` is `web/src/`, `hub/` is `src/agent_hub/`, `cli/` is `src/agent_platform/`. "CLI twin" names the place
where the agent tool computes the same thing again. Each area below is moved by its own pull request; the table at the
end tracks them.

## What stays in the client, and why

- **End-to-end sealed content** the hub cannot read ([KONZEPT](KONZEPT.md), zero trust): titles and `task.meta`,
  prompts, questions and approvals, `operation.params/result`, chat and tool timelines, work VM, test run, Mac and
  browser events (`workvm.*`, `test.run`, `mac.state`, `browser.*`), the pull-request state a device reads
  (`github.pull_status`) and the sealed link bodies, review verdicts, subscription names and tokens (matching token
  files to records by name, `not_logged_in`), workgroup settings (`settings.workgroup`), whiteboard and community
  texts, names of devices, workgroups, organizations and agents (and any order by those names), attachments.
- **Verification independent of the hub**: opening, sealing, signing and verifying the verified log and every right
  read from it (`canWriteWg`, `canRead`, `isAdmin`, `canRelease`, last admin, support roster, platform roles), the
  signed planners of membership, device and invitation batches, key possession and rotation, device requests sealed
  with HPKE and their signed answers, pairing and handover, build verification, the whiteboard projection of signed
  events. Where such a right also decides which controls are shown, the hub may add a hint field (see M2); the log
  check stays.
- **Pure presentation and local state**: layout, formatting of numbers the hub gave (USD, durations, bytes),
  language strings, local preferences, the user's time zone (local midnight), list windowing, paging, live-frame
  batching and stale-answer guards, ticking clocks.
- **Compatibility fallbacks for older hubs** (task `status`/`urgency`, `agent_path` numbering, old-hub paging): they
  are removed once no supported hub lacks the field, not moved.

## Moved already

- **"Abos" figures** (net free per subscription, headline, Fable variant, history curve, 7-day preview, "usable now x
  of y", next release, least-free order, token-file state): moved by pull request #637 (task `01a24219-07a5`). The hub
  computes them (`GET /v1/me/subscriptions/summary`, `agent_hub.subscriptions.summary`, ADR-091 §3e); the page and the
  tool (`subscriptions summary`) show them as they are. "Model access and quotas" shows the hub's `free_percent` and
  `release_at` of each token file since pull request #898 (owner rule 2026-12-10); `freePercent` of
  `core/credentials/quotas.ts` is gone. Since #898 the hub also decides which subscription records verify, counts the
  subscriptions of the tile "Needs a decision" (`subscription_requests`) and the totals of "Who started whom". Not
  duplicated here.

## Areas

### M1 Agent state, situation and next step of a task (attention)

| Where (web) | What the client computes | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/attention/agent-state.ts:143` `agentState`, `:206` `agentDetail` | the one state word of a task (10 words) from attention, task and main-session state | `attention_row`, task row, session rows | `cli/tasks.py:336` `agent_state` (5 words: closed, working, waiting, no_agent, unknown; other inputs) | `agent_state` (+ `since_kind`) on `attention_row`, task read, main-agent rows and the live frame |
| `core/attention/agent-state.ts:99` `overviewHint` | guesses category/reason from the list filter a row came from | `GET /v1/workgroups/{wg}/tasks?situation=` | no | `attention` (situation, agent state) on each task list row |
| `core/store/slices/attention.ts:48,87,74` `overviewOf`, `situationOf`, `SITUATION_RULES` | copy of the hub's situation and overview rules | `attention_row` | `cli/attention.py:71` `_fits` | `situation`, `overview` on `attention_row` (hub has `situation_of`/`overview_of`, `hub/attention/derive.py:238,265`) |
| `core/store/slices/attention.ts:303` `waitsFor` | the "mine" rule, copy of `hub/attention/read.py:105` | `attention_row` | no | `waits_for` on `attention_row` |
| `core/attention/view.ts:80` `actionOf`, `:67` `RETRY_REASONS`; `core/tasks/placement.ts:192` `offersAutomatic` | what a person may do next (answer, approve, connect, assign, automatic, retry ...) | `attention_row`, `task_row.placement`, `state_reason` | `cli/diagnose.py:43,83,115` `task_next` | `next_action` on `attention_row` and the task row |
| `ui/screens/home/AttentionItem.tsx:66` | who may assign a computer | verified log | no | `may_assign_device` hint on `attention_row` (log check stays) |
| `core/agents/people.ts` `selectAgentAttention` | stand-in attention for main agents without one | `GET /v1/orgs/{org}/main-agents` | no | the route always sends the attention fields |
| `core/attention/situation.ts:24` `situationList` | a second, client-only set of situations (mine/blocked/working/done) | `/attention` | no | the hub's situations (`hub/attention/read.py:157`) |

### M2 Task and session facts (runtime, running, last change, profile)

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/sessions/runtime.ts:6`, `ui/screens/task/TaskScreen.tsx:254`, `ui/task-tabs/sessions/SessionsTab.tsx:89` | runtime of a task (created to closed) and a session (first working to end); the hub's consumption defines both differently | task and session rows | `cli/sessions.py:142`, `cli/tasks.py:511` | done by #661: the hub serves `runtime_ms` and `runtime_since` on task and session rows, one definition; the web `runtimeSeconds(start,end,running,now)`, `SessionsTab.ENDED_STATES` and the CLI's `runtime_seconds(start,end,running,now)` and `sessions.ENDED_STATES` are removed |
| `ui/task-tabs/chat/ChatComposer.tsx:25`, `SessionsTab.tsx:82`, `core/sessions/failover.ts:18`, `core/store/slices/tasks.ts:107` | four copies (three different sets) of the "ended" session states decide Stop/End, the runtime, "interrupted" and the stale-row guard | `session_row.state` | `cli/tasks.py:293`, `cli/sessions.py:176` | done by #661: the hub serves `running` and `controls` on `session_row`; `ChatComposer.ENDED`, `failover.ts` `ENDED`, `slices/tasks.ts` `FINAL`, `OrchestratorAction.RUNNING` and the CLI's `tasks.ENDED` are removed |
| `core/tasks/details.ts:8` `lastChange` | last change = max(state_at, last_activity_at) | task row | `cli/tasks.py:350` | done by #661: the hub serves `last_change_at` on the task row; the web computation and the CLI's `last_change()` are removed |
| `core/sessions/failover.ts:29` `deviceFailure` | ignores `interrupted_at` of ended sessions | session row | `cli/tasks.py:304` | done by #661: the hub sends `interrupted_at: null` once a session ended; the ended-state filters of web `deviceFailure` and CLI `device_failure` are removed |
| `SessionsTab.tsx:150` | is the session's device reachable | `GET /v1/orgs/{org}/devices` | `cli/sessions.py:155` | done by #661: `device_online` on `GET /v1/sessions/{session}`; the CLI's `device_reachable()` is removed (the web shows the hub's own `online` of the device list) |
| `core/profiles/profiles.ts:54` `sessionRole` | effective rights profile (own, nearest parent, task) | session rows | no | done by #661: the hub serves `effective_profile` on session rows (`effective_many`); `sessionRole` is removed |
| `ui/screens/task/TaskScreen.tsx:85,213`, `TaskFields.tsx:252`, `TaskModes.tsx:60`, `TaskProfile.tsx:54` | which task actions exist (menu, start agent, modes, profile) | task row | no | done by #661: the hub serves `actions` on the task row (no `set_profile` for an analysis or an orchestrator task); the client gates each control with its verified write right and the hub's action |
| `core/credentials/switches.ts:69` | newest model switch by scanning org audit rows | `GET /v1/orgs/{org}/audit` | no | done by #661: the hub serves `model_switch` on `GET /v1/tasks/{task}`; `loadModelSwitch` and `SWITCH_ACTION` are removed |

### M3 Usage, consumption, billing and prices

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/store/slices/usage.ts:113` `taskUsage` | task token totals, cost and bases summed per session | session `usage` | no | the hub's `/v1/tasks/{task}/consumption` `total` (exists, `hub/consumption/read.py:392`) + `context_share` |
| `core/consumption/machines.ts:22,214` `SIZE_CAPACITY`, `machines` | reserved core-hours/GiB-hours from a client size table | sealed events + consumption | `cli/machines.py:32,146` | the hub's `equivalent.resources` (exists); size table from the hub |
| `core/billing/billing.ts:102` `priceRows` | customer prices = list price x platform factor | `GET /v1/orgs/{org}/billing` `price_list.body` | `cli/billing.py:86` | `price_list.customer` |
| `ui/settings/sections/billing/index.tsx:44` | total = tokens + runtime per row | billing rows | `cli/billing.py:62,73` | `total_micro_usd` per row |

### M4 Subscription status and model access (after #637)

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/subscriptions/subscriptions.ts:110,114,891` `needStatus`, `asksOwner`, `ownerRequests` | status from `need`, "asks the owner", the decision list (its count in the tile is the hub's `subscription_requests` since #898; the need of an unreadable reading is the hub's, `store.need_of`) | `need` (`hub/subscriptions/need.py`) | `cli/subscriptions.py:340` | `need.status`, `need.asks_owner` per item |
| `core/credentials/subscriptions.ts:272` `entryOf`, `:325` | since #898 the status follows the hub's `need` (a blocker: login needed), no longer the reading; "most room" order stays | same | `cli/subscriptions.py:381` | `need.status` per item; hub order |
| `core/credentials/quotas.ts:44` `quotaBars` | moved by #898: the browser picks no row (the database keeps one row per window, `hub.quota_snapshot`) | `GET /v1/me/quotas` | `cli/modelaccess.py:78`, `cli/inbox.py:134` | done |
| `ui/settings/sections/model-quotas/index.tsx:43` | moved by #898: the release of a token file is the hub's `release_at`, what is left its `free_percent` | org quotas | no | done (`release_kind` not needed: the page names an exhausted one by its state) |
| `core/credentials/model.ts:97` `modelChoices` | models for "auto" = intersection; the hub accepts the union (`hub/me/routes.py:257`) | `GET /v1/config` | no | `models.auto` on `/v1/config`, the list the hub enforces |
| `core/credentials/model.ts:81` | a stored model the config no longer allows reads as default | `GET /v1/me` | no | `model_id_effective` |

### M5 Overview counters across organizations

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/attention/tiles.ts:60,68,83,98` | tile counters summed over orgs, open total, here/elsewhere split | `/v1/orgs/{org}/attention/summary` per org | `cli/attention.py:237-262` | `GET /v1/me/attention/summary` with `open_total` and per-org entries |
| `core/tasks/counts.ts:80` | task counters summed over orgs | `/v1/orgs/{org}/tasks/counts` | no | cross-org counts |

### M6 Device capacity, monitoring and fleet

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/org/capacity.ts:56,61,71` | why capacity is low: the client reads the reasons the hub names and judges none itself. The reasons are the memory, the promise, the queue and an older runner's slots (`memory`, `promised`, `queued`, `slots`, `hub/scheduler/core.py:134,247-273`); the CPU is no reason of the warning any more (ADR-819) | `capacity_reasons` | no | served: `capacity_reasons` on device rows |
| `core/org/capacity.ts:112,120,129` | memory use, the device's load score and the session limit per VM, read as the hub serves them. The load score is a figure of its own beside the warning (ADR-819: the larger of CPU use and RAM use, what the hub places new sessions by; `hub/scheduler/core.py:285,302`, `hub/scheduler/load.py:111`); `cpu_use` is gone | `memory_use`, `load`, `session_limit` | no | served: `memory_use`, `load`, `session_limit` |
| `core/monitoring/overview.ts:409`, `core/store/slices/monitoring.ts:202` | VM of each session by one request per session | overview + sessions | no | `vm_id` on overview sessions |
| `core/monitoring/memory.ts:93`, `ui/screens/monitoring/MonitoringScreen.tsx:24`, `tree.ts:82` | counts of memory alarms, low capacity, unassigned | overview | no | `summary` on `/v1/monitoring/overview` |
| `core/monitoring/overview.ts:369`, `series.ts:120` | network rate from two counter samples | overview, series | no | `net_rx_rate`/`net_tx_rate` |
| `core/monitoring/series.ts:20,46` | range table and window | `/v1/monitoring/series` | `cli/inbox.py:50,149` | `range=` parameter |
| `core/platform/fleet.ts:219,236,293`, `PlatformFleetScreen.tsx:381` | VM group, counts, CPU share, summary over truncated lists | `/v1/platform/fleet` | no | `group`, `group_counts`, `cpu_share`, `summary` |

### M7 Invitations

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/org/invites.ts:286,205` `inviteStatuses`, `openInvites` | status open/opened/registered/settled/accepted | `GET /v1/orgs/{org}/invites` + log | `cli/orgs.py:207`, `cli/names.py:120` | `status`, `accepted_by` per row (log check may stay) |
| `core/platform/invites.ts:58` | platform invitation expiry clamp | `POST /v1/platform/invites` | `cli/security.py:199` | hub takes `hours`, sets `expires_at` |

### M8 GitHub accounts and device choice per purpose

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/github/identities.ts:552,564,588`, `ui/screens/wg-settings/GithubDefault.tsx:39` | which accounts a task may use, the automatic account | `GET /v1/me/github-identities` (rule in `hub/github/identities.py:97`) | no | usable workgroups and default per identity |
| `core/github/connection.ts:265,271,290`, `core/credentials/subscriptions.ts:332,352`, `core/pulls/status.ts:97` | which device can serve a GitHub sign-in, a subscription login, a pull status; preselection | `GET /v1/me/devices` | `cli/devicereq.py:313`, `cli/identities.py:393`, `cli/subscriptions.py:388`, `cli/pulls.py:254` (each a different rule) | `can` and preferred device per purpose on device rows |

### M9 Notifications and community

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/notifications/text.ts:78-143` | parses the colon-joined `ref` back into data | `GET /v1/notifications` | no | structured `detail` |
| `core/notifications/text.ts:231` | where a click leads | rows + `/v1/me` | no | `target` |
| `core/store/slices/notifications.ts:111`, `core/store/slices/community.ts:96` | unread counts adjusted locally between reads | `/v1/me`, `/v1/community` | `cli/inbox.py:95` filters unread per page | `unread` in read answers and frames; `?unread=1` |
| `ui/screens/community/MessageActions.tsx:13` | which message actions a person has | messages + moderator | no | `actions` per message |

### M10 Pull-request links

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/pulls/status.ts` | asked a device even for merged/closed links (until #699); still reads the state of a link without an outcome fresh through a device and does not show `watch` (ADR-608) | `hub.pr_link.outcome`, served since #699 as `outcome` and `outcome_at` on the link rows; the stored state of a link without an outcome is served since ADR-608 as `watch` on the link rows (state, `current`), once a link has a report | `cli/pulls.py`: it takes the outcome and reads no device for it, and follows `watch` while `current` is true | `outcome`, `outcome_at` on link rows |
| `core/pulls/links.ts:189,219` | links per task by reading all workgroup links | `/v1/workgroups/{wg}/pr-links` | no | `pr_links`, `pr_open` on the task row |

### M11 Audit filters

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/monitoring/audit.ts:498,504` | time filter applied on loaded pages | `/v1/orgs/{org}/audit` | none (no filter) | `from`/`to` parameters |
| `core/monitoring/actors.ts:40` | agent handles `#42.1` | audit `actors` | `cli/inbox.py:256` | `handle` per actor |

### M12 Placement, VM switch and orchestrator

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/tasks/placement.ts:172` `validChoice` | effective default placement | `/v1/workgroups/{wg}` | no | done by #659: the hub serves `effective_placement` and `default_stale`; `validChoice` is removed |
| `core/tasks/placement.ts:152` `applyAutomatic` | second request for "automatic" | `POST /v1/tasks` | no | done by #659: `POST /v1/tasks` takes `placement: "automatic"`; `applyAutomatic` and `releaseTaskPlacement` are removed |
| `core/tasks/vmswitch.ts:81,106` | upgrade status and sessions without state | `vm_upgrade` | no | done by #659: the hub serves `upgrade.status` and `upgrade.without_state`; `switchStatus` and `withoutState` are removed |
| `core/agents/hosted.ts:185` | the hosted orchestrator's next step | `/v1/me/orchestrator` | no | done by #649: the hub serves the orchestrator `status` (ADR-320 §1a) and the page derives nothing |
| `core/store/slices/agents.ts:75,80` | which agent is the main orchestrator | `/v1/me/agents` | no | dropped: since #432 (ADR-432, KONZEPT E-63) a user has any number of orchestrators and none is the main one, so there is nothing to serve |

### M13 Working modes

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/modes/modes.ts:106,120` | modes a mode needs, transitively | `GET /v1/modes` (`hub/modes/store.py:80`) | no (reads the 409) | `needs_all` per mode |

### Borderline items (LOW), handled with their area when it is touched

Stale reading marks and warning levels (`ui/subscriptions/texts.ts:17`, `subscriptions.ts:908`), monitoring staleness
copy (`overview.ts:357`), context share and cost unit (`overview.ts:381,386`), VM queue groups (`platform/vm-queue.ts:87`,
no screen uses it), pairing outcome (`agents/pairing.ts:275`), Mac download offer (`org/download.ts:16`), invitation
expiry range (`members/InviteSection.tsx:14`), session hidden-node count (`home/SessionTree.tsx:77`), done window 7 days
vs 24 h (`attention/load.ts:42`), task "No PR" flag (`TaskItem.tsx:218`), push subscription lookup by endpoint
(`push/api.ts:114`), the fix-conflicts instruction text kept twice (`pulls/instruction.ts:11`, `cli/pulls.py:95`),
landing organization (`account/session.ts:467` vs `cli/devicereq.py:306`).

The GitHub waiting card (`core/github/waiting.ts:148,194`, CLI twin `cli/waiting.py:126,161`) is computed from the
sealed `session.status`; moving it needs the runner to report held operations as plain metadata first and is planned
after M1.

## Moves

| Area | Pull request | State |
|---|---|---|
| Abos figures | #637 (task `01a24219-07a5`) | done (with the merge of #637) |
| M1 Agent state, situation and next step | #644 | done (merged) |
| M2 Task and session facts | #661 | done by #661; the session check of `hosted.ts` was removed by #649 |
| M3 Usage, consumption, billing and prices | #645 | open |
| M4 Subscription status and model access | - | planned after #637 (Abos) and #641 (model choice) |
| M5 Overview counters across organizations | #662 | open; the subscriptions on "Needs a decision" follow #637 |
| M6 Device capacity, monitoring and fleet | #646 | open |
| M7 Invitations | #648 | open |
| M8 GitHub accounts and device choice per purpose | #656 | open |
| M9 Notifications | #658 | open |
| M9 Community | #664 | open |
| M10 Pull-request links | #699 | done (merged); #608 (ADR-608) also serves the stored state of an open pull request as `watch` on the link rows, which the CLI follows - the web's move of that part is open |
| M11 Audit filters | #653 | open |
| M12 Placement, VM switch and main agent | #659 | placement and VM switch done by #659; the main agent row was dropped with #432 (merged); the hosted orchestrator's next step was done by #649 (merged) |
| M13 Working modes | #654 | open |
