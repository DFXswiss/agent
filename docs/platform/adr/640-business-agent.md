# ADR-640: The business agent – a task with the working mode `business` that works on the revenue of agent.dfx.swiss around the clock and mails the owner one report a day

Status: Proposed (2026-12-04; concept only – nothing is built until the owner takes the decisions of §10 and orders
the steps of §9).
On acceptance it amends [ADR-098](098-working-modes.md) §5 (outside messages are content-free) by the
one exception `report.mail` (§4).
The Telegram channel of [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md)
carries content of the user's own conversation to the Telegram accounts the user linked; whether that agrees with
[E-57](../KONZEPT.md#e-57) (the daily mail as the only written exception to content-free messages to persons outside
the platform) is open for the owner ([Offene Abweichungen](../KONZEPT.md#d-offen)): the channel is built pending the
owner's E-57 decision.
Amended by the owner decision of 2026-12-14 in [ADR-695](695-auto-merge-per-task-and-pull-request.md) ("merge by default"): the hub merges every finished pull request into `develop` by itself, also one of a task this concept proposes (since ADR-1276 only a head in a class that changes nothing in production); where this ADR says "the owner merges", that now holds for releases only.
Target of [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): where this concept lets "the device" or "the runner" open the mailbox record and send the mail (the mailboxes row of the context, §4.1, the consequences), the central executor opens the record and sends it, never a runner device of the platform (§4, P4); the hub still never sees the text.

- [KONZEPT](../KONZEPT.md): [E-57](../KONZEPT.md#e-57), [E-14](../KONZEPT.md#e-14), [E-15](../KONZEPT.md#e-15), [E-32](../KONZEPT.md#e-32), [E-46](../KONZEPT.md#e-46), [E-49](../KONZEPT.md#e-49), [E-50](../KONZEPT.md#e-50), [E-56](../KONZEPT.md#e-56), [§5 Punkt 2](../KONZEPT.md#k-5-b2), [§8 Punkt 5](../KONZEPT.md#k-8-b5), [§8 Punkt 6](../KONZEPT.md#k-8-b6), [§10 Punkt 3](../KONZEPT.md#k-10-b3),
  [§12 Punkt 5](../KONZEPT.md#k-12-b5), [A4](../KONZEPT.md#a-4), [A15](../KONZEPT.md#a-15), [A22](../KONZEPT.md#a-22)
- Deviates from DESIGN.md: no
- Summary: The business agent is an ordinary task in a workgroup "Business" of the operator's organization with the new working mode `business` and an own read-mostly profile `business`;
  the mode's driver wakes its main session every few hours and once a day at a fixed time (models never poll), the session reads aggregated business figures through a new read operation `business.figures`, researches, keeps its notes in its workspace (context checkpoints) and sends one report a day to the task owner with a new operation `report.mail` from a mailbox the owner released;
  everything that changes something goes through the normal process as a task the owner orders

## Context

The owner's words of 2026-12-04 are recorded verbatim in [E-57](../KONZEPT.md#e-57): an agent that works 24/7 only on
the business success of agent.dfx.swiss (earning real money), analyses all data and the whole state, thinks about
marketing and everything that brings revenue, writes the owner one e-mail every 24 hours with what is most urgent,
talks with the owner in the terminal when the owner has time, has access to all relevant data, and is consistent with
the existing processes.

What exists and what this concept builds on:

- Element: Tasks as the unit of all work
  - Where: [KONZEPT §2 Punkt 5](../KONZEPT.md#k-2), [ADR-107](107-captured-tasks.md)
  - What it already does: every piece of work is a task with urgency `low`/`normal`/`high`/`urgent` ([A22](../KONZEPT.md#a-22))
- Element: Working modes and drivers
  - Where: [ADR-098](098-working-modes.md) §1–§4, `src/agent_runner/modes/drivers.py` (`Step`, `DRIVERS`, `wake`), `contracts/modes/test.json`
  - What it already does: a mode adds a brief, operations and a driver to a task; the driver runs in the runner, keeps its state in `runner.mode_driver`, is taken over by another device, requests operations that act with the task's access (the chooser named for the audit only, ADR-636) and wakes the session with a platform prompt that is never lost (`wake_deferred`)
- Element: Rights profiles
  - Where: [ADR-094](094-rights-profiles-and-agent-roles.md), `contracts/ops/classes.json`
  - What it already does: a task's operation types and read reach, enforced by hub, runner and guest
- Element: Read-only analysis
  - Where: [ADR-097](097-process-analysis.md)
  - What it already does: the read tools `get_usage`, `list_audit`, `list_workgroup_operations`, `get_metrics`; a brief as a harness section; the report as chat output
- Element: Context continuity
  - Where: [ADR-072](072-session-context-resume.md), [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md), [ADR-087](087-device-failure.md)
  - What it already does: encrypted checkpoints of the transcript (since the ADR-072 addendum of 2026-12-12 no workspace: the code comes back from git), restore on any VM; the hub restarts failed main sessions; drivers survive device moves
- Element: Billing
  - Where: [ADR-062](062-prepaid-credit-and-usage-billing.md), [E-14](../KONZEPT.md#e-14)–[E-17](../KONZEPT.md#e-17)
  - What it already does: credit per organization, `hub.charge`, `hub.credit_account`, `hub.price_list`, provider cost in `hub.usage_counter`; the organization is the cost bearer
- Element: Mailboxes
  - Where: [ADR-099](099-mailboxes-read-by-the-platform.md)
  - What it already does: mailbox credentials of a member, released to workgroups, read by the device (`mail.find`); never in a VM
- Element: Outside messages
  - Where: [ADR-098](098-working-modes.md) §5 (`notifications`, `notify.send`), §7 (access D4)
  - What it already does: planned, not built; ADR-098 §5 makes every message to a person outside the platform content-free (by analogy with the session pings of [§12 Punkt 5](../KONZEPT.md#k-12-b5));
    since [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) the hosted orchestrator's conversation reaches the Telegram accounts its user linked explicitly, a channel of that one conversation and not a notification - pending the owner's E-57 decision (whether that agrees with [E-57](../KONZEPT.md#e-57) is open for the owner)
- Element: Talking to a task
  - Where: [ADR-484](484-cloud-task-window.md), [ADR-544](544-window-ssh-tmux-attach.md) ([E-56](../KONZEPT.md#e-56))
  - What it already does: the task page and `agent-platform window open <task>` (real `tmux attach` to the main session)
- Element: The platform role `operator`
  - Where: [ADR-465](465-operator-profiles.md) §2, [03-api.md](../spec/03-api.md)
  - What it already does: a role read from the verified platform log; `platform:admin` (for example `/v1/platform/fleet`) is wider: `operator` or `inviter`

Three existing forms were considered and are **not** the business agent:

- The **hosted orchestrator** ([ADR-320](320-hosted-orchestrator.md)) may by the owner's decision of 2026-12-01 only
  capture tasks and manage sessions; it has no operation type, no read tool beyond tasks and no mail.
  The business
  agent must read figures, research and send a mail.
  (Since [ADR-912](912-orchestrator-reads-code-and-web-pages.md),
  2026-12-10, the orchestrator may look up code and web pages read only; it still has no mail, no `dfx.debug` and no
  write.)
- The **process analysis** ([ADR-097](097-process-analysis.md)) has a profile that is never widened (§2) and no work VM,
  browser or outside message; it is one report over one period, not a standing role.
  Its read tools and its brief
  pattern are reused.
- A **new session or task kind** ("scheduled task"): ADR-097 already rejected a separate session type because it
  duplicates chat, costs and attention; and the platform has no scheduler of tasks – the mode driver is that scheduler.

## Decision

### 1. What it is on the platform

- **An ordinary task** "Business agent" in a workgroup **Business** of the operator's organization (DFX), owned by the
  owner.
  It is not private and not an orchestrator.
  Its readers are the members of that workgroup; the owner decides
  who they are (§10 D9 recommends the owner alone).
- **The working mode `business`** (a new catalogue entry `contracts/modes/business.json`, [ADR-098](098-working-modes.md)
  §1): brief = the harness section "Working mode: business", operations = `business.figures` and `report.mail` (§3, §4),
  driver = `business` (§2), settings (sealed under the workgroup key like every mode setting, ADR-098 §3):
  `cycle_hours` (default 4), `report_at` (default `07:00`), `report_tz` (default `Europe/Zurich`), `report_mailbox`
  (the *name* of a mailbox record, never an address), `daily_cap_usd` (default 40, §2.5), `fixed_costs_usd_month`
  (hardware and other costs the platform does not know).
  `needs`: none.
  As every mode it is never on by default.
  The
  owner switches it on and off in the web or with the agent tool (ADR-098 §3); the sentence path (`task.mode`) is not
  open to this task's own session, because its profile has no class `write`.
  Switching it off stops the cycles at the
  next step.
- **An own profile `business` of the operator's organization** (the own profiles of
  [ADR-094](094-rights-profiles-and-agent-roles.md) §2 at organization scope, created by the owner, put on the task;
  not a built-in role, because built-in roles are derived from classes and this one is a hand-picked set).
  An own
  profile is a **closed list of types**, snapshotted when it is assigned (ADR-094 §1: a type added by a later release
  is missing until the profile is changed, which fails closed).
  The list, by name: the `read` types of
  `contracts/ops/classes.json` except `dfx.debug` and `mail.find` (§3.2, §10 D11); the `delegate` types
  (`subagent.request`, `subagent.instruct`, `subagent.stop`); the `ask` types `human.question`, `human.approval` and
  `task.complete`; `browser.open`, `browser.close`, `workvm.request`, `workvm.release` (only so that its research
  children can have them, below); and, from the step that ships each of them (§9), `business.figures` and
  `report.mail` – in that step the owner changes the profile and assigns it to the task again.
  Read reach `all`, which
  since [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) ([E-72](../KONZEPT.md#e-72) point 2C) is only the
  session's own workgroup and the organization level ([ADR-089](089-sessions-read-like-their-human.md) as amended):
  the figures of other DFX workgroups come from the hub's `business.figures` (§5), not from the read tools.
  Everything else is
  refused, in particular every type of the classes `write`, `review`, `merge`, `scan` (so also `task.mode`),
  `person.request` (it captures a task for another member, [ADR-351](351-agreements-with-people-on-the-platform.md)
  §5; §10 D8), `test.run`, `mac.request`, `mac.release`, `dfx.debug` and `mail.find`.
- **Research in children that never see the figures.**
  The brief tells the main session not to browse or use a work
  VM itself, but to give a research question to a child started with a second own profile `business_research`: the
  browser and work VM types, `get_context`-like reads, reach `workgroup` (only workgroup Business), and **without**
  `business.figures`, `report.mail`, `mail.find` and `dfx.debug` (ADR-094: a child is never wider than its parent, so
  the parent's list must contain the browser types).
  Leaving out the type is not enough: a child is a session of the
  same task, so `get_operation` (scoped by task) would return the results of the task's `business.figures` operations
  and `get_task_messages` the chat with the daily reports.
  So the runner also refuses to a session with the profile
  `business_research` the reads of its own task's operations and messages (`get_operation`, `list_operations`,
  `get_task`, `get_task_messages`, `get_whiteboard` of the task) – keyed on the profile's name, as ADR-097 §2 and §7
  key the checks of the analysis role on the name `analysis` (an addition, §8).
  The child gets the question in its
  prompt, never the figures, and answers with what it found.
  The main session's own use of the browser is refused by
  the brief only; that residual risk is the owner's decision D7 (§3.1, §10).
- **One per operator organization:** the mode refuses a second task with `business` on in the same organization
  (`mode_conflict`, E-05: the answer names the running one).
- **Urgency `low`** (A22).
  The business agent never does time-critical work; it is the first to wait when the quota
  is short (§2.4).

### 2. Running 24/7

#### 2.1 A rhythm, not an endless turn
"24/7" is a standing role that is woken on a rhythm, because models never poll and never wait (ADR-098 §4).
Between
two turns the session is `idle` and then suspended; a suspended session costs nothing (ADR-098 §4; ADR-062 §3:
runtime is not metered while `suspended`).

The driver `business` (a `Driver` in `agent_runner/modes/drivers.py`, registered in `DRIVERS` next to `test`) has two
steps:

- Step: `cycle`
  - When: every `cycle_hours` after the last cycle
  - What it requests: `business.figures {since: last cycle}`
  - Wake text (platform prompt, content-free): "The business mode has new figures (operation X).
    Work one cycle as your rules say."
- Step: `report`
  - When: daily at `report_at` in `report_tz`
  - What it requests: `business.figures {since: last report}`
  - Wake text (platform prompt, content-free): "The business mode asks for today's report (operation X).
    Write it and send it with `report.mail`."

**Additions to the driver frame this needs (§8):** `Current` carries no mode settings today (drivers.py `Current`)
and the catalogue's settings schema allows only the empty object (`contracts/modes/mode.json` `settings`), so the frame
passes the task's mode settings to `step()` and the schema admits the settings of `business`; the frame has one fixed
wake text (drivers.py `WAKE`), so a driver may name its own content-free wake text, stored with the wake; the frame
keeps one waiting wake per task and mode and a newer one replaces it (drivers.py `_save`), so a `cycle` falling due
while the `report` wake waits would drop the report – the frame keeps the one waiting wake and puts it with its kind
into `Current`, and the precedence is fixed once: a `report` replaces a waiting `cycle`, a `cycle` never replaces a
waiting `report` (the driver skips it); and `step()` sees no pause, so `Current` also carries the task's
pause state with its reason and figure (quota, credit), which the fixed-text mail of §4.4 names.

`Step.next_in` is the time to the earlier of the two.
The driver never runs a model (drivers.py docstring); it only
requests the read and wakes the session.

**One cycle** (the brief): read the notes file `business/notes.md` of the workspace (its memory, §2.3); read the new
figures and compare them with the notes; work on the most valuable open question (a research question given to a
child with the profile `business_research`, which browses or computes in a work VM; the model's own web search if D7
keeps it; a draft of a text or a task); update the notes (findings, hypotheses, proposals with
status, decisions asked); end the turn.
**The report** (§4) is the same plus the mail.

#### 2.2 Restarts, releases, VM moves and device moves
- **Runner restart or release:** the driver's state is in `runner.mode_driver` and reported to the hub; a wake that
  cannot be delivered stays in `wake_ref` and goes out at a later pass (drivers.py steps 1 and 5).
- **VM move, new golden, idle suspend:** the session is restored from its context checkpoint (the transcript,
  [ADR-072](072-session-context-resume.md)) on any VM.
  Since the ADR-072 addendum of 2026-12-12 a checkpoint holds no
  workspace, so the notes file survives only in git: the business agent must keep it in a repository and commit and
  push it after every update (until then a checkpoint carried it).
  **Open point for the owner:** the brief does not
  give the business agent such a repository yet; until it does, the restore note names `business/notes.md` as lost
  when it was not committed and pushed, and a paused session with it unsaved holds its VM's golden switch.
- **Device move or failure:** the new device takes the driver over from the state the hub holds
  ([ADR-087](087-device-failure.md), drivers.py step 1).
- **The session failed for a platform reason:** the hub starts it again only when an instruction is unanswered
  ([ADR-371](371-stuck-tasks-the-platform-repairs-itself.md) §1, "nothing to take: no attempt"); an idle business agent
  that fails is covered by the next wake starting a new main session (below).
- **The main session ended** (runtime limit `runtime_exceeded`, a stop): **to build** – today a driver steps only
  while its task has a live main session (drivers.py `run_once`).
  The driver `business` starts a new main session with
  its wake prompt (the follow-up-prompt path of ADR-072 that restores the conversation), except while the task is
  paused for quota or credit (§2.4; then only the fixed-text mail of §4.4 goes out).
  This is a general addition to the
  driver frame for every mode that watches beyond one turn, not a special case.

#### 2.3 Context limits
One conversation over months outgrows any context window.
Claude Code compacts the conversation by itself; what must
survive is not the conversation but the **notes file** `business/notes.md` (current figures with their source and
date, the ranked list of open questions, proposals with status, decisions asked and answered).
The brief makes reading
it the first step of every turn and updating it the last.
A daily report is also kept in the task's chat (the session
output of §4), so the history is the task itself.
Since the ADR-072 addendum of 2026-12-12 no checkpoint
carries the workspace: the notes file survives a VM move only when it is committed and pushed (see the open point
under "VM move" above); before, it never left the workspace checkpoint, sealed for the workgroup
([ADR-072](072-session-context-resume.md) §3).

#### 2.4 Pauses by quota, credit and cap
- **Quota (urgency rule, [ADR-1148](1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md)):** as a
  `low` task its main session is held while the net free figure of the subscriptions its organization's sessions may
  use is below 10 %, and continues by itself once the figure is back at 10 % (after a hold of at least 15 minutes).
  The rule acts only while its switch `urgency_quota_pause` is on (`src/agent_hub/features.json`).
  The hub holds it with a wait of its access order; the attention record of the task is `blocked/urgency_hold`
  (`needs_decision/credit_empty` while the organization's credit is used up), and `urgency_hold` of
  `GET /v1/tasks/{task}` names the hold.
  The rule holds only a main session on the organization's subscriptions: on another access kind it is not held.
  A raise of the task's urgency whose threshold the figure reaches lifts the hold at once, and so does `urgent` always.
  While it is paused the
  driver's wakes wait (they are never lost) and the report is replaced by a **fixed-text mail** the driver itself
  requests (§4.4) – no model is needed for it.
  The driver's wakes are prompts of the held session.
  The hub names the hold, the driver does not judge the figure (rule E-76): it reads the hold from the hub's answer.
- **Credit:** the operator's organization is billed like every organization (ADR-062 §6); an exhausted organization
  pauses it like every task.
- **Daily cap:** a driver requests operations and cannot call a session's read tool such as `get_usage`.
  So the hub's
  answer to the driver report (`PUT /v1/device/tasks/{task}/modes/{mode}/driver`, drivers.py step 6) carries the
  task's consumption of the current day (comparison value and charged amount, from `hub.usage_counter` and
  `hub.charge`, figures the hub holds already) – an addition to the frame (§8).
  Before a `cycle` the driver compares the
  last answer with `daily_cap_usd`; above it, it skips the cycle (counter `skipped_cap`).
  The report always runs; at
  the cap it is the fixed-text mail.
- **Not reused on purpose:** the organization's daily platform budget (`PLATFORM_BUDGET_USD_PER_ORG_DAY`, answer
  `budget_exceeded`, ADR-062 §8) bounds the OpenRouter purchase cost of a whole organization; it cannot bound one task
  and does not count subscription use.
  `daily_cap_usd` is a setting of one task's mode, chosen by the owner, not a
  platform limit; the platform's limit stays the balance ([A5](../KONZEPT.md#a-5)).

#### 2.5 What it costs and who pays
- Measured on 2026-12-03 in the DFX default workgroup (`get_usage` by task): a task of about 90 model requests had a
  comparison value of about 3.9 USD (≈ 0.04 USD a request); 168 tasks used 10 009 USD comparison value over
  104 595 requests that day (≈ 0.096 USD a request on average); the charged amount in that workgroup was 0 USD.
- Estimate: 6 cycles of about 30–40 requests and one report of about 90 requests ≈ 300–330 requests a day ≈
  **10–32 USD comparison value a day** (the cheap task's rate to the day's average; a long-lived context tends to the
  upper end), about 0.1–0.3 % of that day's volume, plus work VM and browser minutes of research.
  The cap
  (`daily_cap_usd`, recommended 40 USD, §10 D10) bounds it without skipping cycles on an ordinary day.
- **Who pays:** the organization of the task, i.e. the operator's organization (ADR-062 §4, the organization is the
  cost bearer).
  Its consumption is booked like every organization's: while a price list is in force, tokens on
  operator subscriptions are charged with the factor `operator` and on the platform key with `platform`
  (ADR-062 §1, `src/agent_hub/billing/outbox.py:7`), and VM runtime on platform devices is charged as well; the
  bookings reduce the operator organization's credit, which the operator sets ([E-14](../KONZEPT.md#e-14)).
  The
  operator therefore pays the provider cost and books the business agent against its own credit; the comparison value
  above is the upper bound of the provider cost.

### 3. Data access

#### 3.1 Principles
- **Read only by default.**
  The profile has no `write` class (§1).
- **Figures, not content.**
  The hub holds content only sealed ([§5 Punkt 2](../KONZEPT.md#k-5-b2)); what it holds in
  plaintext are metadata and figures ([A4](../KONZEPT.md#a-4)).
  The business agent reads customers only as figures.
  It
  never reads the content of other organizations' tasks (it cannot: their keys are not its workgroup's).
- **No personal data beyond what it needs.**
  No names, e-mail addresses, IP addresses or person IDs of customers.
  Per-organization rows only for organizations that are not private; a private organization is one person, so private
  organizations appear only in sums over at least 5 organizations.
- **Every read is audited** ([§8 Punkt 6](../KONZEPT.md#k-8-b6)) as `read.session.<tool>` (ADR-097 §3).
- **What may leave the platform:** only the daily mail to the task owner (§4), and only figures, findings and
  recommendations without personal data or secrets.
  Research requests to the internet (search, browsing) must carry
  no data of the platform.
  **That last sentence is an instruction, not a technical boundary:** a session that holds
  figures of all organizations and can reach the internet could be steered by a researched page into sending figures
  out – the reason ADR-097 §2 gave the analysis no work VM.
  It is narrowed technically by doing research only in
  children with the profile `business_research`, which can neither call `business.figures` nor read the task's
  operation results and chat (§1); the main session's own
  browser and web search remain a residual risk, which the owner accepts or removes with D7 (§10).

#### 3.2 Data, how it is read today, what is missing

- Data: Credit, charges, credit entries of **all** organizations (revenue booked, credit granted/bought, balances, exhausted orgs)
  - Relevant because: revenue
  - Read today with: only org members (`GET /v1/orgs/{org}/billing`) and the operator command `agent-hub billing show`; sessions read no organization-level billing (ADR-097 §3)
  - Missing (to build): `business.figures` (§3.3)
- Data: Provider cost vs charged amount, per model and per kind (`hub.usage_counter`, `hub.charge`)
  - Relevant because: margin
  - Read today with: `get_usage` for the DFX workgroups only
  - Missing (to build): in `business.figures`, over all organizations
- Data: Price list (`hub.price_list`, versions)
  - Relevant because: pricing
  - Read today with: operator command only
  - Missing (to build): in `business.figures`
- Data: Subscriptions and quota (net free)
  - Relevant because: cost and capacity of the operator subscriptions
  - Read today with: the page "Abos"; the hub figure is being built (task 01a24219, pull request #637)
  - Missing (to build): in `business.figures`, the hub's one figure, never a second computation
- Data: Customers: organizations, members, platform access, new and active organizations
  - Relevant because: growth, churn, activation
  - Read today with: names are sealed; counts exist at the hub
  - Missing (to build): counts in `business.figures` (§3.1 rules)
- Data: Tasks and outcomes (created, completed, failed, pull requests merged, [ADR-387](387-tasks-the-system-books-as-completed.md))
  - Relevant because: usage and value delivered
  - Read today with: `list_tasks`/`get_task` in DFX workgroups (ADR-089); figures of other orgs: none
  - Missing (to build): counts per day in `business.figures`
- Data: Monitoring and capacity (devices, VMs, cores and memory used vs present)
  - Relevant because: cost per hour, headroom to sell
  - Read today with: `get_metrics` per DFX workgroup; the fleet only for people with `platform:admin` (the platform role `operator` or `inviter`, `/v1/platform/fleet`), not for sessions
  - Missing (to build): fleet totals in `business.figures`
- Data: Hardware and other fixed costs
  - Relevant because: margin
  - Read today with: not on the platform
  - Missing (to build): the sealed mode setting `fixed_costs_usd_month` (§1)
- Data: Market prices (competitors, model list prices)
  - Relevant because: [E-15](../KONZEPT.md#e-15): fair market average
  - Read today with: the platform browser and the model's web search
  - Missing (to build): –
- Data: Landing page and web analytics
  - Relevant because: marketing funnel
  - Read today with: nothing (no analytics in this repository)
  - Missing (to build): optional: cookie-less daily counts at the web server (page views per path, referring domain, clicks on "Login"/`/app`), no IP, no cookie, no person (§10 D5)
- Data: GitHub (public repository, issues, pull requests)
  - Relevant because: product pace, public interest
  - Read today with: `github.list_*`, `github.get_*` (class `read`)
  - Missing (to build): –
- Data: Community ([E-20](../KONZEPT.md#e-20), [ADR-069](069-community-chat.md))
  - Relevant because: engagement
  - Read today with: content is sealed under the community key
  - Missing (to build): optional: counts only (messages per day, distinct posters per week) in `business.figures` (§10 D6)
- Data: Mailboxes (sales or support inbox)
  - Relevant because: leads, complaints
  - Read today with: `mail.find` of a mailbox released to workgroup Business ([ADR-099](099-mailboxes-read-by-the-platform.md))
  - Missing (to build): nothing to build, but **not by default**: `mail.find` returns sender, recipients, subject and text (ADR-099 §4), i.e. customer content and personal data, which [E-57](../KONZEPT.md#e-57) and §3.1 exclude.
    Only if the owner decides the exception (§10 D11) and releases a mailbox; then its contents never leave the task except as counts and anonymous themes
- Data: The DFX exchange database (`dfx.debug`, [ADR-110](110-dfx-debug-queries-by-the-platform.md))
  - Relevant because: – (another product)
  - Read today with: –
  - Missing (to build): not used; the profile excludes it

#### 3.3 The new read operation `business.figures`
- Class `read`; parameters `{since, until?, group?: "day"|"week"}`; at most 92 days (as ADR-097).
- Answered by a new hub device route `GET /v1/device/business/figures` from tables the hub already holds in plaintext
  (`hub.charge`, `hub.charge_daily`, `hub.credit_account`, `hub.credit_entry`, `hub.usage_counter`, `hub.price_list`,
  task, session and operation rows, membership counts, fleet samples, the net free figure of #637).
  Sums per day and
  per kind; per-organization rows by organization ID only for organizations that are not private (§3.1).
- **Who may:** only a session of a task that has the mode `business` on, in an organization the verified platform log
  names as the operator's, while the mode chooser **and every member with write access to the task's workgroup** hold
  the platform role `operator` of the verified platform log – the role only, not `platform:admin`, which also covers
  `inviter` (03-api.md).
  Hub and runner check it when the mode is switched on and at every call.
  The gate needs no
  person of the turn: a turn typed into the window has no identifiable typist (E-52, ADR-544: the hub relays only the
  SSH ciphertext), and PR #636 gives a typed turn the task's access, not the typist's identity.
  Because everyone who can
  instruct the session in any way holds the role, the agent's reads cannot widen for anyone (since ADR-636 they follow
  the task, not the person instructing): nobody without the role reads figures across organizations through the
  agent.
  A writer without the role added later makes every further
  call `forbidden` until removed.
  Anyone else: `forbidden`.
  Hub and runner check it (ADR-094 enforcement); the runner checks the
  form of every row and drops the rest (ADR-097 §3).
- Audit: `read.session.business_figures` and `read.device.business.figures`.

### 4. The daily e-mail

#### 4.1 A new operation `report.mail`, executed by the device
- No operation sends mail today: `mail.find` only reads, `notify.send` of ADR-098 is planned, not built, and is
  content-free by ADR-098 §5.
  The report carries content, so it is a **new operation** `report.mail` (class `ask`, like
  `human.question`: a message to the person responsible for the task), not `notify.send`, and on acceptance this ADR
  amends ADR-098 §5 by this one exception.
- **Bound to the mode, not to a class:** by ADR-094 §2 a new `ask` type falls into every built-in role.
  So hub and
  runner refuse `report.mail` (`forbidden`, audited) for every task that does not have the mode `business` on, exactly
  like `business.figures` (§3.3); an analysis task, a review child or any other task can never send it, whatever its
  profile.
- **The device sends it, never the hub**: the parameters are sealed like every operation's; the runner opens them and
  sends the mail over SMTP of the mailbox record named by `report_mailbox` ([§5 Punkt 2](../KONZEPT.md#k-5-b2): the hub
  never sees the text).
  **Credential model:** the owner's own mailbox record of ADR-099 (§2 store, §3 release to a
  workgroup), extended by its SMTP part (host, port, the same secret), used by the runner like `mail.find` uses it
  (`src/agent_runner/mail/executors.py`).
  It is not an access of ADR-098 §7 (an organization's credential used only
  by drivers), because the sender is a person's own mailbox and the session's operation sends it; only the fixed-text
  mail of §4.4 is requested by the driver, with the same record.
- **A send-only release.**
  The owner releases the mailbox to workgroup Business **for sending only** – a new release
  kind next to the read release of ADR-099 §3 (`use.wgs`), which would let every session of the workgroup read the
  inbox with `mail.find`.
  A send-only release gives no `mail.find`; the profile `business` excludes `mail.find` as
  well (§1).
- **Sender and recipient come from the platform**, never from a repository or a parameter: the mailbox must be an own
  mailbox of the task owner with a send-only release to workgroup Business; it sends **to its own address** (the owner writes to
  themself).
  When the account e-mail of [E-55](../KONZEPT.md#e-55) exists, the recipient becomes that address.
  `report.mail` has no recipient parameter.
- **Bounds (formal, [§10 Punkt 7](../KONZEPT.md#k-10-b7)):** at most one succeeded `report.mail` per task and
  **report day** (the date of `report_at` in `report_tz`, a parameter the runner checks against the clock: today, or
  yesterday until the next `report_at`) – a second one for the same day is `rate_limited`; a late mail at 09:00 does not
  block the next day's 07:00 report.
  Plain text, at most 20 KB, no attachment, links only to agent.dfx.swiss.
  Audited as
  every operation; the hub records size, report day and outcome, never the text.
- **Failure:** an SMTP error fails the operation with its code; the runner retries a failed send with growing waits
  (1, 5, 15 minutes) under the same operation.
  A send that still fails is a failed operation the driver sees (§4.4).
- A reply to the mail is not an instruction (as ADR-098 §5 says for `notifications`): the mail ends with the link to
  the task, where the owner answers.

#### 4.2 Time
At `report_at` (default 07:00 Europe/Zurich, §10 D3), every day, also when nothing changed.

#### 4.3 Structure (German, plain text)
Subject: `agent.dfx.swiss – Tagesbericht <Datum>`.

1. **Das Dringendste** – at most three points, most urgent first: what, why (numbers with source), recommendation,
   expected effect, effort.
2. **Kennzahlen** – revenue booked (24 h / 7 d / 30 d), credit granted and bought, provider cost, margin after fixed
   costs, active and new organizations, tasks completed, net free quota, capacity used; each with the change to the
   day before and its source (the operation ID of `business.figures` or the tool).
3. **Entscheidungen für dich** – numbered, each with options and a recommendation; the owner answers in the task.
4. **Was ich seit gestern getan habe** – cycles, research, drafts.
5. **Vorschläge in Arbeit** – status of each proposal (idea, draft ready, waiting for the owner, ordered as task #, done).
6. **Datenlücken** – what it could not read and what would close the gap.

Nothing new: points 1, 3 and 5 still stand; point 2 says "unverändert"; the mail is short.
The owner asked for a
stance every day.

#### 4.4 The fixed-text mail
**The check, not a list of cases.**
At `report_at` plus the bound (2 hours) the driver looks whether a `report.mail`
of that report day succeeded.
While one is still being sent or retried (`received` or `executing`, up to about 21
minutes of retries), the check waits for its outcome.
If none succeeded – whatever the reason: paused for quota or credit, the cap reached, the wake
deferred, the main session ended or failed, the turn ended without calling `report.mail`, the send failed – the driver
requests `report.mail` itself with a fixed text built from metadata only: the reason it knows ("pausiert:
Restkontingent 5,8 % unter 10 % für Dringlichkeit niedrig", or "kein Bericht der Sitzung"), the time of the last
report and the link.
The session's report of that day is then refused (one mail per report day).
If the fixed-text
mail fails as well, the mailbox itself is the problem: the driver reports the step `report_failed` to the hub (drivers.py
step 6, metadata only), and the hub shows it in the task's attention record
([ADR-076](076-situation-view-and-attention-categories.md)) – an addition (§8), because today the attention record
does not read driver steps.

Today a driver steps and records operations only for a live main session of its task (drivers.py `_main_session`,
which drops sessions in a final state).
**Addition to the driver frame (§8):** a driver may record a task-level
operation without a live main session – with its audit row and the chooser as acting user ([A15](../KONZEPT.md#a-15))
– for exactly this case.
It starts no session: a quota or credit pause stays a pause.

### 5. Talking to it
- It is an ordinary task: the owner opens it in the web (task page, tab "Claude Code") or in the terminal with
  `agent-platform window open <task>` (a real `tmux attach` to the main session, [E-56](../KONZEPT.md#e-56),
  [ADR-544](544-window-ssh-tmux-attach.md)), and writes as in any task.
- **Coexistence:** a person's instruction always goes first – the driver hands a waiting instruction over before its
  wake, and a wake that must wait is deferred, never lost (drivers.py step 5).
  That covers prompts sent through the
  platform (web, `task prompt`), which wait in the runner's queue (drivers.py `_instruction_waits`).
  **It does not yet
  cover the window:** a turn typed into the pane never enters that queue ([ADR-544](544-window-ssh-tmux-attach.md),
  `typed_prompt`), so today a wake could arrive in the middle of the owner's conversation.
  Addition to the driver frame
  (§8): a wake is deferred while a typed turn is running (the guest's turn state with the reason `typed_prompt`) and
  for a quiet period after the last typed turn (a frame setting, default 15 minutes).
  Mere attachment does **not**
  defer: `agent-platform window open` reconnects by itself and may stay attached for days (ADR-544), and
  `src/agent_runner/terminal/attached.py` `sessions()` counts readers and writers alike.
  The `report` wake is deferred
  at most 2 hours past `report_at`; after that the driver sends the fixed-text mail (§4.4) instead, so the daily mail
  never stops.
  With that, cycles wait while the owner talks, in the web and in the window alike.
- The conversation and the cycles are the same session with the same notes file, so a decision the owner gives in the
  chat is in the notes before the next cycle (the brief says so).
- A typed turn in the window acts as the task's agent like a prompt (task 01a24211, pull request #636, in progress); the
  business agent needs nothing beyond that.

### 6. What it does by itself and what needs the owner

- By itself: read the figures and data of §3
  - Only through the owner: anything that changes production, prices (`hub.price_list`), credit, customers, invitations
- By itself: research through children with the profile `business_research` (browser, work VM computations) and, if D7 keeps it, the model's own web search
  - Only through the owner: public content: the landing page, the community, GitHub comments or issues, posts anywhere
- By itself: drafts in its workspace: texts, price proposals with evidence, campaign plans, complete task texts
  - Only through the owner: changes to any repository
- By itself: proposals and decisions asked in the daily mail and with `human.question` / `human.approval`
  - Only through the owner: spending money: buying, subscribing, signing up for a service, ads (no operation for it exists, and the brief forbids sign-ins and purchases in the browser)

**The way of a change** is the normal process: the business agent writes the complete task text (owner's words,
goal, acceptance, as the tasks of this repository are written) and asks the owner; the owner (or the owner's hosted
orchestrator, [ADR-320](320-hosted-orchestrator.md)) captures and starts the task; that task opens its draft pull
request first, passes both reviews and the owner merges.
The business agent follows the result in its notes and
reports it.
It captures no task itself: the only operation that captures one, `person.request` (a task for another
member, ADR-351 §5), is not in its profile (§1; §10 D8).

### 7. Consistency with the existing processes

- Process: Tasks on agent.dfx.swiss are the standard
  - How the business agent keeps it: it is a task; every change it proposes becomes a task (§6)
- Process: Draft pull request first, both reviews, the owner merges
  - How the business agent keeps it: it writes no repository; the implementation tasks follow `CONTRIBUTING.md` and `REVIEW.md` of the repository
- Process: Decisions recorded in [KONZEPT.md part B](../KONZEPT.md#teil-b--regeln-und-entscheide-des-auftraggebers) and in ADRs
  - How the business agent keeps it: [E-57](../KONZEPT.md#e-57) and this ADR; its rules are the harness section "Working mode: business", changed only by a pull request
- Process: The agent is the agent of its task (task 01a24211, #636)
  - How the business agent keeps it: its access follows the task, its workgroup and organization; the driver's operations act with the task's access too, the chooser is their acting user for the audit only (ADR-636, drivers.py step 4), and the mode is held or switched off (`chooser_left`) when the chooser loses `wg:write`; the owner is the chooser
- Process: Agents equal to their person ([E-49](../KONZEPT.md#e-49))
  - How the business agent keeps it: unchanged: the profile `business` is a restriction of one task that the owner chooses ([A1](../KONZEPT.md#a-1), ADR-094), not an unequal treatment of agents; the owner keeps every right
- Process: Nothing local, everything central ([E-32](../KONZEPT.md#e-32), [E-50](../KONZEPT.md#e-50))
  - How the business agent keeps it: mode, settings and mailbox live on the platform; the notes file since 2026-12-12 only in git (the open point under "VM move")
- Process: No secrets in chat or repository
  - How the business agent keeps it: the SMTP secret stays in the mailbox record (ADR-099); the address is never written down; fixed costs are a sealed setting
- Process: Text only ([E-46](../KONZEPT.md#e-46))
  - How the business agent keeps it: notes, reports and mails are text
- Process: Read scope ([§8 Punkt 5](../KONZEPT.md#k-8-b5), [ADR-089](089-sessions-read-like-their-human.md))
  - How the business agent keeps it: unchanged; `business.figures` reads figures across organizations only while the chooser and every writer of the workgroup hold the role `operator`, so no person learns more through the agent than the role allows (§3.3; reads follow the task since ADR-636)
- Process: Urgency and quota pauses (task 01a2421b, #639)
  - How the business agent keeps it: urgency `low`; paused first, resumed by itself
- Process: Content-free outside messages ([ADR-098](098-working-modes.md) §5)
  - How the business agent keeps it: unchanged for every other task and person; `report.mail` is the one written exception of [E-57](../KONZEPT.md#e-57) among outside messages, bound to the mode `business`, only to the owner, only once a day;
    the hosted orchestrator's Telegram channel ([ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md)) carries content of the user's own conversation to the accounts the user linked, pending the owner's E-57 decision (whether that agrees with E-57 is open for the owner, [Offene Abweichungen](../KONZEPT.md#d-offen))

### 8. What is built and what is new

Reused unchanged: tasks and urgency (ADR-107), own profiles (ADR-094 §2), the read tools of ADR-097
(`src/agent_runner/queries/analysis_api.py`), checkpoints (ADR-072, `src/agent_runner/contexts/checkpoint.py`),
recovery (ADR-371, `src/agent_hub/sessions/recovery.py`), device moves (ADR-087), billing (ADR-062,
`src/agent_hub/billing/`), the mailbox store and reader (ADR-099, `src/agent_runner/mail/`), the window (ADR-544),
the platform browser (ADR-085) and work VMs (ADR-059).

Reused and extended – the driver frame (ADR-098 §4, `src/agent_runner/modes/drivers.py`) needs, for every mode, not
only for `business`:
- the mode settings in `Current` and a settings schema per mode in `contracts/modes/mode.json` (§2.1);
- a wake text per driver instead of the one `WAKE` (§2.1);
- the task's consumption of the day in the hub's answer to the driver report (§2.4);
- a new main session started by the wake when the task's main session ended, never during a quota or credit pause
  (§2.2);
- wakes deferred while a typed turn runs and for a quiet period after it, the `report` wake at most 2 hours (§5);
- a task-level operation a driver records without a live main session, for the fixed-text mail (§4.4);
- the waiting wake with its kind and its own text, and the task's pause state with reason and figure, in `Current`
  (§2.1);
- the driver step `report_failed` shown in the task's attention record (§4.4).

Extended outside the frame: the mailbox record of ADR-099 gets its SMTP part and a send-only release (§4.1).

New: the mode `business` with its driver and brief; the own profiles `business` and `business_research` (a
configuration) and the runner's refusal of the own task's operations and messages to a session with the profile
`business_research` (code, §1);
`business.figures` with its hub route and its gate; `report.mail` with its gate and the SMTP part of the mailbox record;
optionally the landing-page counts and the community counts.

### 9. Rollout – small steps, each testable

Each step is its own task with a draft pull request first, both reviews and the owner's merge.

- Step: 0
  - What: No build: workgroup Business, a task "Business agent" with urgency `low` and profile `read_only`, the brief as its first prompt; the owner asks it for a report by hand
  - Test that proves it: one report in the chat from `get_usage`, `list_workgroup_operations`, `get_metrics` of DFX's workgroups and web research
- Step: 1
  - What: `business.figures` (contract, hub route, runner check, gate, audit)
  - Test that proves it: the sums equal `agent-hub billing show`; private organizations only in sums ≥ 5; `forbidden` without the mode, for a chooser without the role `operator`, and while any writer of the workgroup lacks it (also one added later); an `inviter` without `operator` is refused; read audit present
- Step: 2
  - What: Driver frame additions of §8 (settings in `Current` and the schema, wake text per driver stored with the wake, the waiting wake and its kind and the pause state in `Current`, the day's consumption in the driver report answer, deferral while a typed turn runs and after it, a task-level operation without a live main session, `report_failed` in the attention record)
  - Test that proves it: for the test mode and a test driver: settings reach `step()`; the own wake text is delivered; a `report` replaces a waiting `cycle` and a `cycle` never replaces a waiting `report`; the pause reason and figure reach `step()`; the answer carries the day's figures; a wake waits during a typed turn and the quiet period but not for a mere attachment;
    a bounded wake goes out at its bound; an operation is recorded and audited with the chooser while no main session lives; `report_failed` shows in the attention record
- Step: 3
  - What: Own profiles `business` (the closed list of §1 with `business.figures` of step 1, without `report.mail`) and `business_research` (configuration, plus the runner's refusal of the own task's reads keyed on its name), mode `business` (catalogue, settings, brief), driver with `cycle` only
  - Test that proves it: the driver wakes on the rhythm, defers while an instruction waits or the owner types, is taken over after a device move, skips above the cap; a write operation, `person.request` and `mail.find` are refused and audited;
    a research child cannot call `business.figures` and gets `forbidden` for `get_operation`, `list_operations`, `get_task`, `get_task_messages` and the task's whiteboard
- Step: 4
  - What: The driver frame starts a new main session when the task's main session ended, never during a pause
  - Test that proves it: after `runtime_exceeded` the next wake starts a session that restores the conversation and reads the notes; during a quota pause none is started
- Step: 5
  - What: `report.mail` (gate on the mode, SMTP part and send-only release of the mailbox record, one mail per report day, retries, the driver's check at `report_at` plus 2 hours with the fixed-text mail); the owner adds `report.mail` to the profile and assigns it again
  - Test that proves it: with the mail double (`src/agent_doubles/mail/smtp.py`): exactly one mail per report day, a 09:00 mail does not block the next 07:00 report, the recipient is the mailbox's own address, no recipient parameter accepted, `forbidden` for a task without the mode (also an analysis task), a send-only release gives no `mail.find`, an SMTP error is retried;
    the fixed-text mail goes out when the session is ended or paused, when the turn sends nothing and when the send failed; the hub never holds the text
- Step: 6
  - What: Step `report` on; one week of daily reports; the owner judges and tunes rhythm and cap
  - Test that proves it: the owner's verdict on the week
- Step: 7
  - What: Optional (D5, D6): landing-page counts, community counts
  - Test that proves it: counts without IP, cookie or person; refused for non-operators

### 10. Decisions of the owner (each with a recommendation)

- #: D1
  - Decision: May the report's content leave the platform by mail (exception to the content-free notifications)?
  - Recommendation: **Yes**, only to the owner's own address, figures and recommendations without personal data or secrets
- #: D2
  - Decision: Which mailbox sends and receives?
  - Recommendation: an own mailbox of the owner with a send-only release to workgroup Business (no reading), sending to itself; later the account e-mail of E-55
- #: D3
  - Decision: Rhythm and time
  - Recommendation: a cycle every 4 hours, the report daily at 07:00 Europe/Zurich, also when nothing changed
- #: D4
  - Decision: May the business agent read figures of all customers (`business.figures`)?
  - Recommendation: **Yes**, figures only, private organizations only in sums ≥ 5, only while the chooser and every writer of workgroup Business hold the role `operator`
- #: D5
  - Decision: Web analytics on the landing page
  - Recommendation: cookie-less daily counts at the web server, no IP, no cookie; the privacy text says so
- #: D6
  - Decision: Community
  - Recommendation: counts only, no reading of messages
- #: D7
  - Decision: Browser and web research, and their residual risk (§3.1: the main session holds all customers' figures and can reach the internet; the rule not to send them out is an instruction)
  - Recommendation: yes, for reading, only in research children with the profile `business_research` that never see the figures; no sign-ins, no purchases, no posts; accept the residual risk of the main session's own browser – or, stricter, take the browser and work VM types out of both profiles and research only with the model's web search
- #: D8
  - Decision: May it capture tasks itself?
  - Recommendation: **No** for now: it writes the task text, the owner or the hosted orchestrator captures it
- #: D9
  - Decision: Who reads workgroup Business (its reports and notes)?
  - Recommendation: the owner alone; more readers later by the owner
- #: D10
  - Decision: Daily cap and urgency
  - Recommendation: 40 USD comparison value a day (above the estimate of 10–32 USD, §2.5), urgency `low`
- #: D11
  - Decision: May it read a sales or support mailbox (customer content and personal data, an exception to E-57 and §3.1)?
  - Recommendation: **No** for now; if yes, only a mailbox the owner releases, and its contents leave the task only as counts and anonymous themes

## Consequences
- The owner gets one mail a day with the most urgent business points, figures with sources and the decisions to take,
  and a standing agent to talk to in the terminal or the web.
- New plaintext at the hub: none (the figures are read from rows the hub holds; the mode's settings are sealed).
- New paths out of the platform: one mail a day to the owner, sent by the device.
- The business agent can recommend, never change; every change is an ordinary task.

## Alternatives considered
- **The hosted orchestrator does it:** forbidden by the owner's decision of 2026-12-01 (ADR-320 §3).
- **An analysis task every day (ADR-097):** read-only by a never-widened profile, no mail, no research, no memory
  across days; it would be a new task each day instead of one standing agent.
- **A scheduler of tasks at the hub:** a second mechanism next to mode drivers, and the hub would have to start
  sessions by itself on content it cannot read; the driver already runs on the device with the sealed state.
- **`notify.send` with content:** that operation is content-free by rule for every person and event; widening it would
  change a rule for all.
  `report.mail` is narrow: one task, one recipient, once a day.
- **A permanent turn that loops:** models never poll and never wait (ADR-098 §4); it would cost quota around the clock.
- **Hub-side report without a model:** no recommendations, no research, no judgement – the owner asks for thinking.

## Deviation from DESIGN.md
None beyond ADR-001.
