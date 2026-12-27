# Business logic in the web client: inventory and moves

Status: working basis, 2026-12-04, read at `develop` 843a3c2.
Owner's decision [E-58](KONZEPT.md#e-58) (2026-12-04): a
business figure, state or rule is computed once, by the hub, and served on a route; the web client shows it, and the agent tool
(`src/agent_platform`) prints the same field.
Neither client computes it a second time.

Paths: `web/` is `web/src/`, `hub/` is `src/agent_hub/`, `cli/` is `src/agent_platform/`.
"CLI twin" names the place
where the agent tool computes the same thing again.
Each area below is moved by its own pull request; the table at the
end tracks them.

## What stays in the client, and why

- **End-to-end sealed content** the hub cannot read ([KONZEPT](KONZEPT.md), zero trust): titles and `task.meta`,
  prompts, questions and approvals, `operation.params/result`, chat and tool timelines, work VM, test run, Mac and
  browser events (`workvm.*`, `test.run`, `mac.state`, `browser.*`), the pull-request state the hub keeps
  (ADR-1137; until ADR-1316 a device read it, `github.pull_status`) and the sealed link bodies, review verdicts, subscription names and tokens (matching token
  files to records by name, `not_logged_in`), workgroup settings (`settings.workgroup`), whiteboard and community
  texts, names of devices, workgroups, organizations and agents (and any order by those names), attachments.
- **Verification independent of the hub**: opening, sealing, signing and verifying the verified log and every right
  read from it (`canWriteWg`, `canRead`, `isAdmin`, `canRelease`, last admin, support roster, platform roles), the
  signed planners of membership, device and invitation batches, key possession and rotation, device requests sealed
  with HPKE and their signed answers, pairing and handover, build verification, the whiteboard projection of signed
  events.
  Where such a right also decides which controls are shown, the hub may add a hint field (see M2); the log
  check stays.
- **Pure presentation and local state**: layout, formatting of numbers the hub gave (USD, durations, bytes),
  language strings, local preferences, the user's time zone (local midnight), list windowing, paging, live-frame
  batching and stale-answer guards, ticking clocks.
- **Compatibility fallbacks for older hubs** (task `status`/`urgency`, `agent_path` numbering, old-hub paging): they
  are removed once no supported hub lacks the field, not moved.

## Moved already

- **"Abos" figures** (net free per subscription, headline, Fable variant, history curve, 7-day preview, "usable now x
  of y", next release, least-free order, token-file state): moved by pull request #637 (task `01a24219-07a5`).
  The hub
  computes them (`GET /v1/me/subscriptions/summary`, `agent_hub.subscriptions.summary`, ADR-091 §3e); the page and the
  tool (`subscriptions summary`) show them as they are.
  "Model access and quotas" shows the hub's `free_percent` and
  `release_at` of each token file since pull request #898 (owner rule 2026-12-10); `freePercent` of
  `core/credentials/quotas.ts` is gone.
  Since #898 the hub also decides which subscription records verify, counts the
  subscriptions of the tile "Needs a decision" (`subscription_requests`) and the totals of "Who started whom".
  Not
  duplicated here.

## Areas

### M1 Agent state, situation and next step of a task (attention)

- Where (web): `core/attention/agent-state.ts:143` `agentState`, `:206` `agentDetail`
  - What the client computes: the one state word of a task (10 words) from attention, task and main-session state
  - Hub data: `attention_row`, task row, session rows
  - CLI twin: `cli/tasks.py:336` `agent_state` (5 words: closed, working, waiting, no_agent, unknown; other inputs)
  - Target: `agent_state` (+ `since_kind`) on `attention_row`, task read, main-agent rows and the live frame
- Where (web): `core/attention/agent-state.ts:99` `overviewHint`
  - What the client computes: guesses category/reason from the list filter a row came from
  - Hub data: `GET /v1/workgroups/{wg}/tasks?situation=`
  - CLI twin: no
  - Target: `attention` (situation, agent state) on each task list row
- Where (web): `core/store/slices/attention.ts:48,87,74` `overviewOf`, `situationOf`, `SITUATION_RULES`
  - What the client computes: copy of the hub's situation and overview rules
  - Hub data: `attention_row`
  - CLI twin: `cli/attention.py:71` `_fits`
  - Target: `situation`, `overview` on `attention_row` (hub has `situation_of`/`overview_of`, `hub/attention/derive.py:238,265`)
- Where (web): `core/store/slices/attention.ts:303` `waitsFor`
  - What the client computes: the "mine" rule, copy of `hub/attention/read.py:105`
  - Hub data: `attention_row`
  - CLI twin: no
  - Target: `waits_for` on `attention_row`
- Where (web): `core/attention/view.ts:80` `actionOf`, `:67` `RETRY_REASONS`; `core/tasks/placement.ts:192` `offersAutomatic`
  - What the client computes: what a person may do next (answer, approve, connect, assign, automatic, retry ...)
  - Hub data: `attention_row`, `task_row.placement`, `state_reason`
  - CLI twin: `cli/diagnose.py:43,83,115` `task_next`
  - Target: `next_action` on `attention_row` and the task row
- Where (web): `ui/screens/home/AttentionItem.tsx:66`
  - What the client computes: who may assign a computer
  - Hub data: verified log
  - CLI twin: no
  - Target: `may_assign_device` hint on `attention_row` (log check stays)
- Where (web): `core/agents/people.ts` `selectAgentAttention`
  - What the client computes: stand-in attention for main agents without one
  - Hub data: `GET /v1/orgs/{org}/main-agents`
  - CLI twin: no
  - Target: the route always sends the attention fields
- Where (web): `core/attention/situation.ts:24` `situationList`
  - What the client computes: a second, client-only set of situations (mine/blocked/working/done)
  - Hub data: `/attention`
  - CLI twin: no
  - Target: the hub's situations (`hub/attention/read.py:157`)

### M2 Task and session facts (runtime, running, last change, profile)

- Where (web): `core/sessions/runtime.ts:6`, `ui/screens/task/TaskScreen.tsx:254`, `ui/task-tabs/sessions/SessionsTab.tsx:89`
  - What: runtime of a task (created to closed) and a session (first working to end); the hub's consumption defines both differently
  - Hub data: task and session rows
  - CLI twin: `cli/sessions.py:142`, `cli/tasks.py:511`
  - Target: done by #661: the hub serves `runtime_ms` and `runtime_since` on task and session rows, one definition; the web `runtimeSeconds(start,end,running,now)`, `SessionsTab.ENDED_STATES` and the CLI's `runtime_seconds(start,end,running,now)` and `sessions.ENDED_STATES` are removed
- Where (web): `ui/task-tabs/chat/ChatComposer.tsx:25`, `SessionsTab.tsx:82`, `core/sessions/failover.ts:18`, `core/store/slices/tasks.ts:107`
  - What: four copies (three different sets) of the "ended" session states decide Stop/End, the runtime, "interrupted" and the stale-row guard
  - Hub data: `session_row.state`
  - CLI twin: `cli/tasks.py:293`, `cli/sessions.py:176`
  - Target: done by #661: the hub serves `running` and `controls` on `session_row`; `ChatComposer.ENDED`, `failover.ts` `ENDED`, `slices/tasks.ts` `FINAL`, `OrchestratorAction.RUNNING` and the CLI's `tasks.ENDED` are removed
- Where (web): `core/tasks/details.ts:8` `lastChange`
  - What: last change = max(state_at, last_activity_at)
  - Hub data: task row
  - CLI twin: `cli/tasks.py:350`
  - Target: done by #661: the hub serves `last_change_at` on the task row; the web computation and the CLI's `last_change()` are removed
- Where (web): `core/sessions/failover.ts:29` `deviceFailure`
  - What: ignores `interrupted_at` of ended sessions
  - Hub data: session row
  - CLI twin: `cli/tasks.py:304`
  - Target: done by #661: the hub sends `interrupted_at: null` once a session ended; the ended-state filters of web `deviceFailure` and CLI `device_failure` are removed
- Where (web): `SessionsTab.tsx:150`
  - What: is the session's device reachable
  - Hub data: `GET /v1/orgs/{org}/devices`
  - CLI twin: `cli/sessions.py:155`
  - Target: done by #661: `device_online` on `GET /v1/sessions/{session}`; the CLI's `device_reachable()` is removed (the web shows the hub's own `online` of the device list)
- Where (web): `core/profiles/profiles.ts:54` `sessionRole`
  - What: effective rights profile (own, nearest parent, task)
  - Hub data: session rows
  - CLI twin: no
  - Target: done by #661: the hub serves `effective_profile` on session rows (`effective_many`); `sessionRole` is removed
- Where (web): `ui/screens/task/TaskScreen.tsx:85,213`, `TaskFields.tsx:252`, `TaskModes.tsx:60`, `TaskProfile.tsx:54`
  - What: which task actions exist (menu, start agent, modes, profile)
  - Hub data: task row
  - CLI twin: no
  - Target: done by #661: the hub serves `actions` on the task row (no `set_profile` for an analysis or an orchestrator task); the client gates each control with its verified write right and the hub's action
- Where (web): `core/credentials/switches.ts:69`
  - What: newest model switch by scanning org audit rows
  - Hub data: `GET /v1/orgs/{org}/audit`
  - CLI twin: no
  - Target: done by #661: the hub serves `model_switch` on `GET /v1/tasks/{task}`; `loadModelSwitch` and `SWITCH_ACTION` are removed

### M3 Usage, consumption, billing and prices

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/store/slices/usage.ts:113` `taskUsage` | task token totals, cost and bases summed per session | session `usage` | no | the hub's `/v1/tasks/{task}/consumption` `total` (exists, `hub/consumption/read.py:392`) + `context_share` |
| `core/consumption/machines.ts:22,214` `SIZE_CAPACITY`, `machines` | reserved core-hours/GiB-hours from a client size table | sealed events + consumption | `cli/machines.py:32,146` | the hub's `equivalent.resources` (exists); size table from the hub |
| `core/billing/billing.ts:102` `priceRows` | customer prices = list price x platform factor | `GET /v1/orgs/{org}/billing` `price_list.body` | `cli/billing.py:86` | `price_list.customer` |
| `ui/settings/sections/billing/index.tsx:44` | total = tokens + runtime per row | billing rows | `cli/billing.py:62,73` | `total_micro_usd` per row |

### M4 Subscription status and model access (after #637)

- Where (web): `core/subscriptions/subscriptions.ts:108,112,118,667` `needStatus`, `asksOwner`, `ownerAsks`, `ownerRequests`
  - What: status from `need`, "asks the owner", the decision list (its count in the tile is the hub's `subscription_requests` since #898; the need of an unreadable reading is the hub's, `store.need_of`)
  - Moved by #1143: the figure "Action needed" of "My subscriptions" and its list "Waiting for your login or check" (with the full list `/subscriptions/all?waiting=1`) are the page's rows whose key the hub names in `owner_requests` of `GET /v1/me/subscriptions/summary` (`core/subscriptions/overview-view.ts` `waiting`); `asksOwner` decides them only for an older hub without that field.
  - Changed by #2859: `/subscriptions` lists nothing; its number of the waiting ones is the hub's `subscription_requests` (`GET /v1/me/attention/summary`), and the rule above decides the rows of `/subscriptions/all?waiting=1` alone.
    For an admin the page splits that number without a count of its own (`core/subscriptions/overview-view.ts` `waitingPlaces`): the keys the summary names are the own ones, a larger number says that an organization's wait as well.
  - Moved by #1233: by the same rule (`ownerAsks`) the number "action needed" of every category and provider line of `/subscriptions` (`TotalLine`; since #2859 only the keys the hub names) and the subscriptions of "Needs a decision" on the home page (`ownerRequests`) are the rows the hub names in `owner_requests`; `asksOwner` decides them only while the hub names none.
  - Hub data: `need` (`hub/subscriptions/need.py`)
  - CLI twin: `cli/subscriptions.py:340`
  - Target: `need.status`, `need.asks_owner` per item
- Where (web): `core/credentials/subscriptions.ts:272` `entryOf`, `:325`
  - What: since #898 the status follows the hub's `need` (a blocker: login needed), no longer the reading; "most room" order stays
  - Hub data: same
  - CLI twin: `cli/subscriptions.py:381`
  - Target: `need.status` per item; hub order
- Where (web): `core/credentials/quotas.ts:44` `quotaBars`
  - What: moved by #898: the browser picks no row (the database keeps one row per window, `hub.quota_snapshot`)
  - Hub data: `GET /v1/me/quotas`
  - CLI twin: `cli/modelaccess.py:78`, `cli/inbox.py:134`
  - Target: done
- Where (web): `ui/settings/sections/model-quotas/index.tsx:43`
  - What: moved by #898: the release of a token file is the hub's `release_at`, what is left its `free_percent`
  - Hub data: org quotas
  - CLI twin: no
  - Target: done (`release_kind` not needed: the page names an exhausted one by its state)
- Where (web): `core/credentials/model.ts:97` `modelChoices`
  - What: models for "auto" = intersection; the hub accepts the union (`hub/me/routes.py:257`)
  - Hub data: `GET /v1/config`
  - CLI twin: no
  - Target: `models.auto` on `/v1/config`, the list the hub enforces
- Where (web): `core/credentials/model.ts:81`
  - What: a stored model the config no longer allows reads as default
  - Hub data: `GET /v1/me`
  - CLI twin: no
  - Target: `model_id_effective`

### M5 Overview counters across organizations

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/attention/tiles.ts:60,68,83,98` | tile counters summed over orgs, open total, here/elsewhere split | `/v1/orgs/{org}/attention/summary` per org | `cli/attention.py:237-262` | `GET /v1/me/attention/summary` with `open_total` and per-org entries |
| `core/tasks/counts.ts:80` | task counters summed over orgs | `/v1/orgs/{org}/tasks/counts` | no | cross-org counts |

### M6 Device capacity, monitoring and fleet

- Where (web): `core/org/capacity.ts:56,61,71`
  - What: why capacity is low: the client reads the reasons the hub names and judges none itself.
    The reasons are the memory, the promise, the queue and an older runner's slots (`memory`, `promised`, `queued`, `slots`, `hub/scheduler/core.py:134,247-273`); the CPU is no reason of the warning any more (ADR-819)
  - Hub data: `capacity_reasons`
  - CLI twin: no
  - Target: served: `capacity_reasons` on device rows
- Where (web): `core/org/capacity.ts:112,120,129`
  - What: memory use, the device's load score and the session limit per VM, read as the hub serves them.
    The load score is a figure of its own beside the warning (ADR-819: the larger of CPU use and RAM use, what the hub places new sessions by; `hub/scheduler/core.py:285,302`, `hub/scheduler/load.py:111`); `cpu_use` is gone
  - Hub data: `memory_use`, `load`, `session_limit`
  - CLI twin: no
  - Target: served: `memory_use`, `load`, `session_limit`
- Where (web): `core/monitoring/overview.ts:409`, `core/store/slices/monitoring.ts:202`
  - What: VM of each session by one request per session
  - Hub data: overview + sessions
  - CLI twin: no
  - Target: `vm_id` on overview sessions
- Where (web): `core/monitoring/memory.ts:93`, `ui/screens/monitoring/MonitoringScreen.tsx:24`, `tree.ts:82`
  - What: counts of memory alarms, low capacity, unassigned
  - Hub data: overview
  - CLI twin: no
  - Target: `summary` on `/v1/monitoring/overview`
- Where (web): `core/monitoring/overview.ts:369`, `series.ts:120`
  - What: network rate from two counter samples
  - Hub data: overview, series
  - CLI twin: no
  - Target: `net_rx_rate`/`net_tx_rate`
- Where (web): `core/monitoring/series.ts:20,46`
  - What: range table and window
  - Hub data: `/v1/monitoring/series`
  - CLI twin: `cli/inbox.py:50,149`
  - Target: `range=` parameter
- Where (web): `core/platform/fleet.ts:219,236,293`, `PlatformFleetScreen.tsx:381`
  - What: VM group, counts, CPU share, summary over truncated lists
  - Hub data: `/v1/platform/fleet`
  - CLI twin: no
  - Target: `group`, `group_counts`, `cpu_share`, `summary`
  - Also served: the active work (`active`, `summary.active_vms`, `summary.active_sessions`) and the paused devices (`summary.paused`)

### M7 Invitations

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/org/invites.ts:286,205` `inviteStatuses`, `openInvites` | status open/opened/registered/settled/accepted | `GET /v1/orgs/{org}/invites` + log | `cli/orgs.py:207`, `cli/names.py:120` | `status`, `accepted_by` per row (log check may stay) |
| `core/platform/invites.ts:58` | platform invitation expiry clamp | `POST /v1/platform/invites` | `cli/security.py:199` | hub takes `hours`, sets `expires_at` |

### M8 GitHub accounts and device choice per purpose

- Where (web): `core/github/identities.ts:552,564,588`, `ui/screens/wg-settings/GithubDefault.tsx:39`
  - What: which accounts a task may use, the automatic account
  - Hub data: `GET /v1/me/github-identities` (rule in `hub/github/identities.py:97`)
  - CLI twin: no
  - Target: usable workgroups and default per identity
- Where (web): `core/github/connection.ts:265,271,290`, `core/credentials/subscriptions.ts:332,352`, `core/pulls/status.ts:97`
  - What: which device can serve a GitHub sign-in, a subscription login, a pull status; preselection
  - Hub data: `GET /v1/me/devices`
  - CLI twin: `cli/devicereq.py:313`, `cli/identities.py:393`, `cli/subscriptions.py:388`, `cli/pulls.py:254` (each a different rule)
  - Target: `can` and preferred device per purpose on device rows

### M9 Notifications and community

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/notifications/text.ts:78-143` | parses the colon-joined `ref` back into data | `GET /v1/notifications` | no | structured `detail` |
| `core/notifications/text.ts:231` | where a click leads | rows + `/v1/me` | no | `target` |
| `core/store/slices/notifications.ts:111`, `core/store/slices/community.ts:96` | unread counts adjusted locally between reads | `/v1/me`, `/v1/community` | `cli/inbox.py:95` filters unread per page | `unread` in read answers and frames; `?unread=1` |
| `ui/screens/community/MessageActions.tsx:13` | which message actions a person has | messages + moderator | no | `actions` per message |

### M10 Pull-request links

- Where (web): `core/pulls/status.ts`
  - What: asked a device even for merged/closed links (until #699); reads the state of a link without an outcome from the hub's row of the core repository's pull request (ADR-1137, ADR-1316 work package P2), no device
  - Hub data: `hub.pr_link.outcome`, served since #699 as `outcome` and `outcome_at` on the link rows; the stored state of a link without an outcome is served since ADR-608 as `watch` on the link rows (state, `current`), once a link has a report
  - CLI twin: `cli/pulls.py`: it takes the outcome and reads no device for it, and follows `watch` while `current` is true
  - Target: `outcome`, `outcome_at` on link rows
- Where (web): `core/pulls/links.ts:189,219`
  - What: links per task by reading all workgroup links
  - Hub data: `/v1/workgroups/{wg}/pr-links`
  - CLI twin: no
  - Target: `pr_links`, `pr_open` on the task row

### M11 Audit filters

| Where (web) | What | Hub data | CLI twin | Target |
|---|---|---|---|---|
| `core/monitoring/audit.ts:503,504` | time filter applied on loaded pages | `/v1/orgs/{org}/audit` | none (no filter) | `from`/`to` parameters |
| `core/monitoring/actors.ts:40` | agent handles `#42.1` | audit `actors` | `cli/inbox.py:256` | `handle` per actor |

### M12 Placement, VM switch and orchestrator

- Where (web): `core/tasks/placement.ts:172` `validChoice`
  - What: effective default placement
  - Hub data: `/v1/workgroups/{wg}`
  - CLI twin: no
  - Target: done by #659: the hub serves `effective_placement` and `default_stale`; `validChoice` is removed
- Where (web): `core/tasks/placement.ts:152` `applyAutomatic`
  - What: second request for "automatic"
  - Hub data: `POST /v1/tasks`
  - CLI twin: no
  - Target: done by #659: `POST /v1/tasks` takes `placement: "automatic"`; `applyAutomatic` and `releaseTaskPlacement` are removed
- Where (web): `core/tasks/vmswitch.ts:81,106`
  - What: upgrade status and sessions without state
  - Hub data: `vm_upgrade`
  - CLI twin: no
  - Target: done by #659: the hub serves `upgrade.status` and `upgrade.without_state`; `switchStatus` and `withoutState` are removed
- Where (web): `core/agents/hosted.ts:185`
  - What: the hosted orchestrator's next step
  - Hub data: `/v1/me/orchestrator`
  - CLI twin: no
  - Target: done by #649: the hub serves the orchestrator `status` (ADR-320 §1a) and the page derives nothing
- Where (web): `core/store/slices/agents.ts:75,80`
  - What: which agent is the main orchestrator
  - Hub data: `/v1/me/agents`
  - CLI twin: no
  - Target: dropped: since #432 (ADR-432, KONZEPT E-63) a user has any number of orchestrators and none is the main one, so there is nothing to serve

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

- Area: Abos figures
  - Pull request: #637 (task `01a24219-07a5`)
  - State: done (with the merge of #637)
- Area: M1 Agent state, situation and next step
  - Pull request: #644
  - State: done (merged)
- Area: M2 Task and session facts
  - Pull request: #661
  - State: done by #661; the session check of `hosted.ts` was removed by #649
- Area: M3 Usage, consumption, billing and prices
  - Pull request: #645
  - State: open
- Area: M4 Subscription status and model access
  - Pull request: -
  - State: planned after #637 (Abos) and #641 (model choice)
- Area: M5 Overview counters across organizations
  - Pull request: #662
  - State: open; the subscriptions on "Needs a decision" follow #637
- Area: M6 Device capacity, monitoring and fleet
  - Pull request: #646
  - State: open
- Area: M7 Invitations
  - Pull request: #648
  - State: open
- Area: M8 GitHub accounts and device choice per purpose
  - Pull request: #656
  - State: open
- Area: M9 Notifications
  - Pull request: #658
  - State: open
- Area: M9 Community
  - Pull request: #664
  - State: open
- Area: M10 Pull-request links
  - Pull request: #699
  - State: done (merged); #608 (ADR-608) also serves the stored state of an open pull request as `watch` on the link rows, which the CLI follows - the web's move of that part is open
- Area: M11 Audit filters
  - Pull request: #653
  - State: open
- Area: M12 Placement, VM switch and main agent
  - Pull request: #659
  - State: placement and VM switch done by #659; the main agent row was dropped with #432 (merged); the hosted orchestrator's next step was done by #649 (merged)
- Area: M13 Working modes
  - Pull request: #654
  - State: open
