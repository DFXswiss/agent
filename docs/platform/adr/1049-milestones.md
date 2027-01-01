# ADR-1049: Milestones – a dated goal that pull requests decide, with its tasks and a checklist

Status: Accepted (2026-12-12; order of the owner).
Behind the feature switch `milestones` (ADR-906 §11,
`src/agent_hub/features.json`).
Supersedes nothing; builds on ADR-084, ADR-608, ADR-650 (pull requests linked to
tasks and their state), ADR-020 (notifications) and ADR-796 (calm pages).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the figures and the shown state count only pull requests of repositories the reader reaches, each once, and hidden ones are no longer counted (section 5).

- [KONZEPT](../KONZEPT.md): [E-04](../KONZEPT.md#e-04), [E-26](../KONZEPT.md#e-26), [E-50](../KONZEPT.md#e-50), [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-70](../KONZEPT.md#e-70), [E-76](../KONZEPT.md#e-76), [E-101](../KONZEPT.md#e-101)
- Deviates from DESIGN.md: no
- Summary: A milestone is an object of its own: a dated goal of an organization (optionally of one workgroup) with a responsible person, whose scope is pull requests of any repository, tasks and checklist items.
  The pull requests and the checklist decide whether it is reached; the tasks are the work that leads there.
  The hub holds IDs, times, codes and counts, computes the state (open, at risk, overdue, reached, cancelled) with one function from stored data, records each transition once and notifies the responsible person of at risk, overdue and reached.
  Title, goal and item texts stay sealed.
  Nothing is deleted: unlinking and removing end a row.
  Hub API, web pages, `agent-platform milestone …` and the session operations `milestone.list`, `milestone.show`, `milestone.link_pr` and `milestone.link_task` reach it.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner ordered a generic object "Milestone".
An organization has about 1000 tasks.
A goal such as "by today,
YubiKey-only staff login is active on production; it needs these pull requests in two repositories and some manual
steps" has no place today: a task holding it drowns among the others, a whiteboard entry drives nothing, and the
dates of a topic need a topic and give no overview.
The owner confirmed the definition: **a milestone contains pull
requests and tasks; the pull requests decide whether it is reached, the tasks are the work that leads to them; steps
without a pull request are checklist items.**

**What exists and is built on** (checked at `d182a03`, the base of this pull request):

- Existing: A pull request linked to a task: `hub.pr_link (wg_id, epoch, tag, task_id, session_id | linked_by, sealed, created_at, outcome, outcome_at, outcome_seen_at)`; the hub cannot read repository and number (the tag is an HMAC under a workgroup key, `sealed` opens only with that key)
  - Where: migrations `0019_session_context`, `0028_pr_index`, `0058_task_completion`; `agent_hub.contexts.store` (`link_pr`, `link_by_user`, `unlink`, `list_links`); `agent_platform.pulls` (`pr list`, `pr show`, `pr link`, `pr unlink`, `open_row`, `lookup`)
  - What a milestone takes from it: the identity of a pull request in a milestone is its link row `(wg_id, epoch, tag)`; the client opens `sealed` exactly as `pr list` does
- Existing: What became of a pull request: `outcome` `merged`/`closed`, set and cleared (a reopened pull request reports `open`) by the device of the session that registered it
  - Where: `POST /v1/device/pr-outcomes`, `agent_hub.tasks.completion._record`
  - What a milestone takes from it: the merged and closed-unmerged inputs of the state
- Existing: The merge state the platform keeps for every link of an open task: `hub.pr_link_watch.state` `clean`, `conflict`, `checking`, `merged`, `closed`
  - Where: migration `0093_pr_watch`, `agent_hub.contexts.watch` (ADR-608)
  - What a milestone takes from it: the second source of merged and closed, as the open list of `pr list` reads it (`list_links` with `open_only`, migration `20261212090638_pr_link_open`)
- Existing: A person's link is removed with `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`; the trigger of `hub.row_history` keeps the old row (E-66, `agent_hub.storage.history`)
  - Where: `agent_hub.contexts.store.unlink`
  - What a milestone takes from it: a milestone link whose link row is gone has the state `missing` (section 3)
- Existing: Rights: `org:member`, `org:admin`, `wg:read`, `wg:write`, `task:read`, `task:write`; an admin reads every workgroup
  - Where: `agent_hub.orgs.rights` (`can`, `require`, `wg_access`), ADR-058
  - What a milestone takes from it: the rights of section 5
- Existing: Sealed names of the organization: `topic.profile`, `filter.profile` (org scope, `ref` = object ID); whiteboard entries with one kind in two scopes (org and wg)
  - Where: 04-crypto.md §4.3, 03-api.md §10, `contracts/enums/event-kinds.json`
  - What a milestone takes from it: `milestone.profile` and `milestone.item` (section 2)
- Existing: Content-free notifications: recipient, kind, org, workgroup, task, `ref`, two times; the kind list is a check constraint
  - Where: `hub.notification` (`0001_hub`, last widened in `20261211141501_monitor`), `agent_hub.notifications.rules` (ADR-020)
  - What a milestone takes from it: three new kinds (section 4)
- Existing: Background jobs `<area>/jobs.py:JOBS` with `Job(name, interval_seconds, run)`
  - Where: `agent_hub.jobs` (ADR-027 §4)
  - What a milestone takes from it: the job `milestones.evaluate`
- Existing: The audit: the closed list `contracts/enums/audit-actions.json` and its copy `agent_hub.audit.actions`, detail schemas `agent_hub.audit.detail_schemas`, read actions by `read_resource=`
  - Where: ADR-027 §4
  - What a milestone takes from it: the actions of section 6
- Existing: Operations: types `agent_hub.operations.types`, schemas `contracts/ops/<type>.params.json` / `.result.json`, formal checks `agent_runner.operations.checks`, executors `<area>/executors.py:EXECUTORS`, rights profiles `agent_hub.profiles.model`;
  a type whose work the hub does when it accepts the registration, from clear fields of the registration (`person.request`, ADR-351, `register.person_request`)
  - Where: `agent_hub.operations.register`
  - What a milestone takes from it: the session operations of section 8
- Existing: The feature switch: `src/agent_hub/features.json`, `agent_hub.features` (`FEATURES`, `KIND_FEATURES`), `HubRouter(feature=)`, `GET /v1/config` `features`; web `web/src/core/work/features.ts` (`featureOn`, route `handle`); the agent tool asks the hub (`agent_platform.work`, `agent_platform.deviceretire`)
  - Where: ADR-906 §11, ADR-1006
  - What a milestone takes from it: the switch `milestones` (section 10)
- Existing: Calm building blocks `web/src/ui/calm/` (`Overview`, `FullListPage`, `StateLabel`, `TimeLabel`, `ActionGroup`, `Disclosure`, `NameWithId`, `CopyButton`), the one-place check `web/tests/ui/one-place.test.tsx`, the calm guard `web/e2e/volume/calm.ts`
  - Where: ADR-796, ADR-642
  - What a milestone takes from it: the pages of section 9
- Existing: The time zone of a request: `UTC` or a region's zone of the zone database, checked against `zoneinfo.available_timezones`
  - Where: ADR-906 §6, `agent_hub.tasks.query`
  - What a milestone takes from it: the zone of a target (section 3)

**Why a milestone is none of the existing objects.**

- *A task* (ADR-107) is work with an agent, a status and a chat; a milestone is not worked on by an agent and has no
  chat.
  Modelled as a task it would sit among the 1000 tasks, count in the situation view's tiles and be closed by
  the platform's own completion rules (`agent_hub.tasks.completion`), whose rule is about the pull requests one task
  opened, not about pull requests of many tasks and repositories.
- *An epic* (ADR-906 §2) is a task of level epic whose tree lives in one workgroup (ADR-906 invariant 3) and whose
  progress counts its children; a milestone spans workgroups and repositories and is decided by pull requests, not
  by children.
- *A sprint* (ADR-906 §4) belongs to a board of a topic, holds each task at most once and is about capacity in a
  time box; a milestone is about one dated result and a task may serve several milestones.
- *A topic* (ADR-107 §3) is a category of tasks (Jira's project) with fields and a workflow; it has no state that can
  be reached.
- *A whiteboard entry* (ADR-020) is sealed text the hub cannot evaluate; it has no date, no scope and no state.
- *The task's due date* (ADR-906 §5) is a day of one task and is not built on the base.

## Decision

### 1. Data model

Hub migration `<id>_milestones` in the ID series `hub` (`scripts/new_migration.py hub milestones --purpose "…"`,
`-- requires:` the newest hub migration on the base).
Every table: `REVOKE ALL … FROM PUBLIC`, `GRANT SELECT, INSERT,
UPDATE ON … TO {writer}` – **no DELETE** – and the keep trigger of `agent_hub.storage.history.HISTORY` for UPDATE, so
an overwritten target, responsible person or tick stays in `hub.row_history` (E-66).
Every hub column holds an ID, a
time, a code of a closed list or a number (ADR-003, ADR-046); the visibility list of 04-crypto.md gains the row of
section 2.

```sql
CREATE TABLE hub.milestone (
  id             uuid        PRIMARY KEY,                 -- UUIDv7 chosen by the client (it is the ref of the sealed profile)
  org_id         uuid        NOT NULL,
  wg_id          uuid        NULL,                        -- NULL: a milestone of the organization
  responsible_id uuid        NOT NULL,                    -- a user
  target_day     date        NOT NULL CHECK (target_day BETWEEN '1900-01-01' AND '2999-12-31'),
  target_time    time(0)     NULL,                        -- NULL: the end of the target day
  target_zone    text        NOT NULL,                    -- 'UTC' or a region's zone (ADR-906 §6)
  due_at         timestamptz NOT NULL,                    -- computed by the hub when the target is written (section 3)
  reached_at     timestamptz NULL,                        -- set once, by the hub, with the transition to reached
  cancelled_at   timestamptz NULL,
  cancelled_by   uuid        NULL,
  created_at     timestamptz NOT NULL,
  created_by     uuid        NOT NULL,
  updated_at     timestamptz NOT NULL,
  updated_by     uuid        NOT NULL,
  CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL)),
  CHECK (reached_at IS NULL OR cancelled_at IS NULL)
);
CREATE INDEX milestone_open ON hub.milestone (org_id, due_at, id) WHERE reached_at IS NULL AND cancelled_at IS NULL;
CREATE INDEX milestone_ended ON hub.milestone (org_id, updated_at DESC, id DESC)
  WHERE reached_at IS NOT NULL OR cancelled_at IS NOT NULL;

CREATE TABLE hub.milestone_pr (                           -- a pull request in the scope: a link row of hub.pr_link
  id            uuid        PRIMARY KEY,
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  wg_id         uuid        NOT NULL,
  epoch         integer     NOT NULL CHECK (epoch >= 1),
  tag           text        NOT NULL CHECK (tag ~ '^[A-Za-z0-9_-]{43}$'),
  task_id       uuid        NOT NULL,                     -- the link row's task when it was added
  added_at      timestamptz NOT NULL,
  added_by      uuid        NOT NULL,                     -- the person, or the task owner for a session
  session_id    uuid        NULL,                         -- set when a session added it (section 8)
  ended_at      timestamptz NULL,
  ended_by      uuid        NULL,
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX milestone_pr_live ON hub.milestone_pr (milestone_id, wg_id, epoch, tag) WHERE ended_at IS NULL;
CREATE INDEX milestone_pr_link ON hub.milestone_pr (wg_id, epoch, tag) WHERE ended_at IS NULL;

CREATE TABLE hub.milestone_task (
  id            uuid        PRIMARY KEY,
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  task_id       uuid        NOT NULL REFERENCES hub.task (id),
  added_at      timestamptz NOT NULL,
  added_by      uuid        NOT NULL,
  session_id    uuid        NULL,
  ended_at      timestamptz NULL,
  ended_by      uuid        NULL,
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE UNIQUE INDEX milestone_task_live ON hub.milestone_task (milestone_id, task_id) WHERE ended_at IS NULL;
CREATE INDEX milestone_task_of ON hub.milestone_task (task_id) WHERE ended_at IS NULL;

CREATE TABLE hub.milestone_item (                         -- a checklist item; its text is the sealed milestone.item
  id            uuid        PRIMARY KEY,                  -- UUIDv7 chosen by the client (the ref of the sealed text)
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  org_id        uuid        NOT NULL,                     -- the milestone's organization: the selection of its kept versions
  position      integer     NOT NULL CHECK (position >= 1),
  created_at    timestamptz NOT NULL,
  created_by    uuid        NOT NULL,
  done_at       timestamptz NULL,
  done_by       uuid        NULL,
  ended_at      timestamptz NULL,
  ended_by      uuid        NULL,
  CHECK ((done_at IS NULL) = (done_by IS NULL)),
  CHECK ((ended_at IS NULL) = (ended_by IS NULL))
);
CREATE INDEX milestone_item_of ON hub.milestone_item (milestone_id, position) WHERE ended_at IS NULL;

CREATE TABLE hub.milestone_transition (                   -- append-only (hub.refuse_change, SELECT and INSERT only)
  milestone_id  uuid        NOT NULL REFERENCES hub.milestone (id),
  seq           integer     NOT NULL CHECK (seq >= 1),
  state         text        NOT NULL CHECK (state IN ('open', 'at_risk', 'overdue', 'reached', 'cancelled')),
  reasons       text[]      NOT NULL,                     -- codes of section 3
  at            timestamptz NOT NULL,
  cause         text        NOT NULL CHECK (cause IN ('write', 'job')),
  notified      uuid        NULL,                         -- the notification row written for it (section 4)
  PRIMARY KEY (milestone_id, seq)
);
```

- **No foreign key to `hub.pr_link`.**
  A person may remove a link row (`pr unlink`); a key would either block that
  existing command or cascade into the milestone.
  The milestone keeps its row and shows the link as `missing`
  (section 3).
- **Ending instead of deleting** (a choice of this design; E-66 binds only what the software deletes of its own accord):
  unlinking a pull request or a task and removing a checklist item set
  `ended_at`/`ended_by`; a tick taken back clears `done_at`/`done_by`, whose old values the keep trigger holds.
  Cancelling sets `cancelled_at`/`cancelled_by`.
  No route and no job deletes a row of these tables.
- **The workgroup of a milestone never changes** (the same reason as ADR-906 invariant 3: who reads it reads its
  scope).
  An organization milestone stays one.
- **Bounds** (ADR-086, ADR-906 invariant 8): at most 100 live pull requests, 100 live tasks and 50 live checklist
  items per milestone, 500 milestones neither reached nor cancelled per organization; beyond it `413 quota_exceeded`
  with `detail.quota {scope, limit, used}`, the refusal of the bound of task links (`agent_hub.tasks.links`); `scope`
  is `object` for a bound of one milestone and `org` for the open milestones (the closed list of the error contract).
- **Kept versions** (`agent_hub.storage.history.HISTORY`): `milestone` by its organization (watched: responsible
  person, target, due time, reached, cancelled), `milestone_pr` by its workgroup, `milestone_task` by its task,
  `milestone_item` by its organization (its own `org_id`, the one column the item adds to the sketch above, so its
  versions belong to the organization's export); the end and the tick columns are watched.
  `milestone_transition` is
  append-only (`hub.refuse_change()`, grants `SELECT, INSERT`): the notification is written before the transition
  row, so `notified` is set with its insert.
- **Export and storage bounds** (02-data-model.md section 3, ADR-111): the org export (`agent_hub.backup.tables`)
  carries `milestone` and `milestone_item` by their organization, `milestone_pr` by its workgroup, `milestone_task` by
  its task, after the task rows, and the append-only `milestone_transition` by its milestone and `milestone_operation`
  (section 8) by its operation; `target_time` is written as `HH:MM:SS`, the export's form of a `time`.
  In
  `agent_hub.storage.bounds` the milestone, its links and items are entities with the bounds above, the transitions and
  the kept operation answers records kept by decision (E-66).

### 2. Sealed names

Two sealed event kinds, each in two scopes like the whiteboard kinds (04-crypto.md §4.3), bodies in
`contracts/events/objects.json`, taken by the hub only while `milestones` is on (`KIND_FEATURES`):

| Kind | Scope | Author | Right at `lh` and at receipt | Body |
|---|---|---|---|---|
| `milestone.profile` (`ref` = the milestone; `wg`, `task` empty) | org, for a milestone of the organization | user | a manager of the milestone (section 5); at creation `org:admin` | `{title, goal}`: title 1–120 characters on one line, goal 1–500 characters |
| `milestone.profile` (`ref` = the milestone; `task` empty) | wg, for a milestone of a workgroup | user | `wg:write` | the same |
| `milestone.item` (`ref` = the item; `task` empty) | the scope of its milestone | user | a contributor of the milestone (section 5) | `{text}`: 1–300 characters |

The kind matrix (`agent_hub.log.events.KIND_RULES`, `contracts/enums/event-kinds.json`) holds what a reader can
verify from the signed log: `org_member` in the org scope and `wg_write` in the wg scope.
The finer rights of
section 5 (a manager for the profile, at creation an admin) are checked by the hub, and only the milestone routes take
the two kinds.
The one way into `hub.event`, `agent_hub.events.store.append_events`, refuses them as
`kind_not_allowed` before anything is stored or replayed unless its caller is the milestone service
(`routed=True`, `agent_hub.events.store.ROUTED_KINDS`): `POST /v1/events` (which refuses them first with the pointer
of the event, like `session.input`, `agent_hub.events.routes.ROUTED_ONLY`), the events beside an org log batch
(`POST /v1/orgs/{org}/log`, which any member may post with an entry of their own, for example a `trust` of
themselves), the org's creation, a device's outbox push and every area.
So no member can overwrite a title, a goal or
an item text through a generic way (Review 1 run 2 of the pull request found the org log path open).

The newest verified event of a `ref` wins, as for `topic.profile`.
The hub stores the events and never opens them; a
reader who cannot open them sees the neutral label "Milestone" and the hub's figures (ADR-906 invariant 16).
Not
delivered to devices.
The visibility row of 04-crypto.md: "Milestones (ADR-1049): IDs, organization, workgroup,
responsible person, target day, time and zone, the computed due time, the IDs of linked tasks and of linked
pull-request link rows, checklist positions, who ticked an item and when, every state and its reason codes; title,
goal and item texts stay sealed."

### 3. The state, one function

`milestones.state.evaluate(m, prs, items, now) -> State(state, reasons, figures)` in `agent_hub.milestones.state`,
the one place the state is computed; every route, the job and the operations call it with rows read in the same
transaction.
No client computes a state (`CONTRIBUTING.md`, "The frontend shows what the database holds"; E-58).
The list and the job decide by the same rule from counts (`state.decide`, which `evaluate` calls as well).
The list reads the state of each pull request from `hub.milestone_pr.state`, which triggers keep in the transaction of every write of a link row or its watch.
A writer of a link row never waits for a row of `hub.milestone_pr`, which would close a circle of locks: the trigger leaves a row another transaction holds as it is.
Such a row, and one just linked, which a writer that began before does not see, can differ from its link row; the triggers mark both in `hub.milestone_pr_check`.
One write of a link corrects at most 100 rows of `hub.milestone_pr`, so it stays within 100 ms however many milestones hold the pull request.
When more rows name the link, the trigger marks the link as a whole, and the job corrects its rows page by page and removes the mark (migration `20261227075200_milestone_link_bound`).
The job corrects such a row in its next pass, so the list of the open milestones is behind for 60 seconds and the length of a pass at most, unless the row is held again at that moment.
The job corrects the marked rows of every milestone in each pass and removes a mark after 10 minutes, longer than any transaction of the hub lives.
For a reached or cancelled milestone the list reads the state of a marked pull request, or of one whose link is marked, from its link rows, in the statement that counts, so these are never behind; the milestone's own page and its parts always read the link rows.

**Inputs.**

- `m`: `due_at`, `reached_at`, `cancelled_at`.
- `prs`: for each live row of `hub.milestone_pr`, the state of its pull request, read from what the platform keeps
  for its link row (the reads of `pr list`, no device read, no GitHub request):
  - `merged` when `pr_link.outcome = 'merged'` or `pr_link_watch.state = 'merged'`;
  - `closed` (closed without a merge) when not merged and `pr_link.outcome = 'closed'` or
    `pr_link_watch.state = 'closed'`;
  - `missing` when the link row does not exist any more (a person removed it from its task);
  - `open` otherwise (no outcome and a watch state `clean`, `conflict`, `checking`, or no watch row).
    A reopened pull request is `open` again: its device reports `open` and the hub clears `outcome`
    (`completion._record`), and the watch reads it again.
- `items`: each live checklist item, done or not.
- `now`: the hub clock.

**Due time.**
`due_at` is computed when the target is written: with `target_time` the local time on `target_day` in
`target_zone`; without it the first instant of the day after `target_day` in `target_zone` (the end of the target
day).
An ambiguous local time (the hour a clock is set back) takes its first occurrence; a local time that does not
exist (the hour a clock is set forward) is refused with `400 request_invalid` at `/target/time`.
The zone is checked
as ADR-906 §6 checks `tz`.
The client sends the zone the person chose, by default the browser's or the machine's
zone, so "by today" means the person's day.

**Rule.**
With `R = 72 hours`, in this order, the first that holds decides:

1. `cancelled_at` set → `cancelled`.
2. `reached_at` set → `reached` (latched: once reached, a milestone stays reached, section 4).
3. at least one live pull request or live item, every live pull request `merged` and every live item done →
   `reached`.
4. `now >= due_at` → `overdue`.
5. `now >= due_at - R` while the milestone has a live pull request or a live item (something is still open: rule 3
   did not hold), or a live pull request is `closed` or `missing` → `at_risk`.
6. otherwise → `open`, also a milestone with no live pull request and no live item (reason `empty`).

**Reasons** (codes of `contracts/enums/milestone-reasons.json`, all that hold, in this order): `due_soon` (rule 5's
time part), `pr_closed`, `pr_missing`, `empty`, `prs_open` (a live pull request is `open`), `items_open` (a live item
is not done).
`reached` and `cancelled` carry none.

**Figures** (answered with the state, in the milestone's `figures`): `prs {total, merged, open, closed, missing}`,
`items {total, done}`, `tasks {total}` – live rows only.
Beside them the function names what is `missing`: the live
pull requests that are not merged and the live items that are not done, by ID, in the order of section 7.
`missing`
is no part of `figures`: the detail route answers it as its own field `missing {prs, items}`, with the pull requests
of workgroups the reader cannot read left out (section 5), so a list never names a hidden row by ID.

**Why these choices.**

- *72 hours* covers a weekend: a target on Monday turns at risk on Friday, while people are there to act.
  One fixed
  rule and no setting per organization: a second rule per organization would be a second truth of "at risk".
- *A pull request closed without a merge* can never become merged unless it is reopened, so the milestone cannot be
  reached as it stands: at risk at once, whatever the date.
  A person reopens the pull request or unlinks it from the
  milestone (and links its successor).
- *A missing link* is no evidence either way (REVIEW.md, "An automatic write on uncertain data"): it counts as not
  merged and makes the milestone at risk until a person links the pull request to a task again or unlinks it from the
  milestone.
- *An empty milestone* is never reached: "reached" with nothing to reach would notify the responsible person of a
  success that did not happen.
  It is `open` with the reason `empty` until it has scope, and overdue at its due time:
  every milestone starts empty (scope is added after creation), so "at risk" for an empty one would notify the
  responsible person of every new milestone at once (Review 1 of the pull request).
- *Tasks do not decide*: the owner's definition.
  A task's state is the situation view's, shown beside the milestone.
- *Latched reached*: a merged pull request stays merged; latching keeps a reached milestone from flipping back when a
  person later edits its checklist, and makes the one notification of "reached" final.

**Known limit.**
The watch reads the links of open tasks only (ADR-608).
A pull request a person linked to a task
(`linked_by`) that was closed before the pull request ended has no reported outcome and keeps its last watch state;
the milestone shows it `open` until the task is reopened or the pull request is linked to an open task.
Since the ADR-608 amendment of 2026-12-22 the hub stores the end of such a pull request itself when the link's watch
row names it, the hub's own records tie it to the link's task (`hub.core_pull_task`), its repository is one the hub's
reader keeps current and the reader keeps it ended.
For every other pull request the hub knows in the clear (a device's involvement row or a member named it), the job
`pulls.linked` stores it by the reader's state or the hub's own read (ADR-1316 D-2, ADR-608 section 4).
A pull
request a device registered keeps getting its outcome from that device (`POST /v1/device/pr-outcomes`).

### 4. Evaluation, transitions and notifications

- **When.** (a) In the transaction of every write of section 7 (create, edit, link, unlink, add, tick, remove,
  cancel; cause `write`). (b) The job `milestones.evaluate` (`agent_hub.milestones.jobs:JOBS`, every 60 seconds,
  `initial_delay_seconds` 30; it does nothing while the switch is off) evaluates every milestone that is neither
  reached nor cancelled, in steps of 5 by `due_at`, one transaction per milestone that changed its state, under
  the row lock of the milestone (cause `job`).
  After each step and each transaction it pauses 30 ms, so no request waits for a long piece of its work
  (ADR-1191 section 3).
  It catches what changes without a write of this area: the clock (at risk, overdue) and the
  state of a pull request (an outcome or a watch report).
- **A transition** is recorded when the computed state differs from the state of the newest
  `hub.milestone_transition` row of the milestone (none: the first evaluation, at creation, records the first row).
  A
  change of reasons alone is no transition.
  With a transition to `reached` the same transaction sets `reached_at`.
  The row lock makes two evaluations of one milestone record at most one transition.
- **Notifications.**
  A transition to `at_risk`, `overdue` or `reached` writes one `hub.notification` row in the same
  transaction: recipient the responsible person (only while they are an active member of the organization and, for a
  milestone of a workgroup, read that workgroup), kind `milestone.at_risk`, `milestone.overdue` or
  `milestone.reached`, `org_id`, `wg_id` of the milestone, `task_id` NULL, `ref` = `<milestone id>:<seq>`; its ID is
  stored in `notified`.
  So there is exactly one notification per transition, also when a write and the job meet:
  the second evaluation finds the state recorded and writes nothing.
  A milestone that leaves at risk and enters it
  again has a new transition and a new notification.
  `cancelled` and `open` notify nobody.
  The migration widens
  `notification_kind_check` by the three kinds; the web client composes the sentence from the kind and the
  milestone's sealed title (ADR-020: notifications stay content-free); the existing delivery of a notification row
  applies unchanged.

### 5. Rights

| | Milestone of the organization | Milestone of a workgroup |
|---|---|---|
| Read (list, show) | `org:member` | `wg:read` of its workgroup (an admin reads every workgroup, ADR-058) |
| **Manager**: create | `org:admin` | `wg:write` |
| **Manager**: edit target, responsible person, title and goal; cancel | `org:admin`, or the responsible person | `wg:write` |
| **Contributor**: link and unlink pull requests and tasks; add, tick and remove checklist items | `org:member` | `wg:write` |

- The responsible person is an active user member of the organization, and of a workgroup milestone one with
  `wg:write` on its workgroup (`400 request_invalid` at `/responsible_id` otherwise).
- **Linking a task** needs `task:read` on it; of a workgroup milestone only tasks of its workgroup, of an organization
  milestone tasks of any workgroup of the organization.
- **Linking a pull request** names a link row `(wg_id, epoch, tag)` that exists; the person needs `wg:read` on its
  workgroup; of a workgroup milestone only link rows of its workgroup.
  The client finds the row with `pr show`'s
  lookup (`agent_platform.pulls.lookup`); a pull request linked to no task is first linked to one (`pr link --task`).
- **A session** (section 8) links only link rows whose `task_id` is its own task, and only its own task; the task
  owner needs the contributor right on the milestone at the registration (H2 of the registration already requires
  `wg:write` on the task's workgroup).
- **A reached or cancelled milestone** takes no change of its scope, items, target or responsible person
  (`409 conflict` with `detail.reason` `milestone_ended`); its sealed title and goal may still be corrected by a
  manager.
- **What a reader cannot read is counted, never shown.**
  The state and the figures of a milestone of the organization
  count every live row, also pull requests and tasks of workgroups the reader cannot read: the state is one fact,
  the same for every reader and for the notification.
  The answer names such rows only by their number
  (`hidden {prs, tasks}`), never by ID, task or state – the exception ADR-906 invariant 2 decides for the bound of a
  container, applied here for the same reason.
- **Amendment of 2026-12-28 ([ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md)), for pull requests.**
  It replaces the rule above from the package RA-07 on, because a number can reveal a repository.
  - The figures and the shown state follow the reader's reach, so two readers can see different ones.
    A pull request of a repository the reader does not reach is neither shown nor counted, and `hidden.prs` ends.
  - A pull request linked in two workgroups counts once.
  - The hub computes figures and state per reach in the background and stores them; a request only reads them ([E-101](../KONZEPT.md#e-101)).
  - The recorded transition stays one fact over every live row: it decides when the milestone has ended, and only admins see it.
    A notification says only what its recipient reaches, and it is sent only when the state also holds within that reach.
  - Tasks stay as above: `hidden.tasks` names no repository.

### 6. Audit

New actions in `contracts/enums/audit-actions.json` and `agent_hub.audit.actions`, detail schemas in
`agent_hub.audit.detail_schemas`; target kind `milestone`, target ID the milestone, `org_id` and `wg_id` of the
milestone, `task_id` where a task is linked:

- Action: `milestone.create`
  - Detail: `{wg_id, responsible_id, target_day, target_time, target_zone, due_at}`
- Action: `milestone.edit`
  - Detail: `{changed: {<field>: {from, to}}}` for `target_day`, `target_time`, `target_zone`, `due_at`, `responsible_id` (a sealed title or goal is a new `milestone.profile` event, recorded by the event store)
- Action: `milestone.cancel`
  - Detail: `{state_before}`
- Action: `milestone.pr_link` / `milestone.pr_unlink`
  - Detail: `{link, wg_id, epoch, tag, task_id, session_id}`
- Action: `milestone.task_link` / `milestone.task_unlink`
  - Detail: `{link, task_id, session_id}`
- Action: `milestone.item_add` / `milestone.item_remove`
  - Detail: `{item, position}`
- Action: `milestone.item_done` / `milestone.item_undone`
  - Detail: `{item}`
- Action: `milestone.state`
  - Detail: `{seq, from, to, reasons, cause, notified}` (actor the hub)
- Action: `read.milestones` / `read.milestone` / `read.milestone.prs` / `read.milestone.tasks` / `read.milestone.items`
  - Detail: the read log of the five read routes (`read_resource`): the list, one milestone and the pages of its three parts

An audit detail is flat (strings, integers, booleans and null, `agent_hub.audit.detail_schemas`): `milestone.edit`
writes each changed field as `<field>_from` and `<field>_to` (for example `due_at_from`, `due_at_to`) instead of the
nested `changed` object, and `milestone.state` writes its reasons as one comma-separated text in their order
(`due_soon,prs_open`; empty for none).

A session's change is audited with the session as actor on behalf of the registration's `triggered_by`, as every
operation (`agent_hub.operations.steps.audit_step`).

### 7. Hub API

Area `agent_hub.milestones` (`routes.py:router`, every route `feature="milestones"`, `auth="browser"`,
`right="org:member"` on `{org}`, the finer rights of section 5 in the service).
Answers carry milliseconds
(03-api.md §1).
Errors are existing codes only: `request_invalid` with pointers, `not_found` (also for a milestone
the caller cannot read), `forbidden`, `id_conflict` (a client-chosen ID taken with other content), `conflict` with
`detail.reason` `milestone_ended`, and `quota_exceeded` for the bounds.

Every answer is `200`, as everywhere in the hub (no route answers `201`); a link answers `created` (false for the same
live link again, which changes nothing).
The edit is a `PUT` with optional fields, as `PUT /v1/tasks/{task}/fields`:
the contract index knows bodies only for `POST` and `PUT`.

- Route: `POST /v1/orgs/{org}/milestones`
  - Request: `{id, wg_id?, responsible_id, target {day, time?, zone}, event}` (`event`: the sealed `milestone.profile`, stored in the same transaction)
  - Answer: `{milestone}`; the same ID with the same content again answers it, other content `409 id_conflict`
- Route: `GET /v1/orgs/{org}/milestones`
  - Request: `state=open|ended` (default `open`), `status?` (`open|at_risk|overdue`: only the open ones in that state now, not with `ended`), `wg?`, `task?` (the milestones the task, or one of its link rows, belongs to), `limit` 1–50 (default 20), `cursor`
  - Answer: `{items: [milestone], counts {open, at_risk, overdue, live, ended, all}, next_cursor, profiles {<id>: <newest milestone.profile event>}}`; `open` ordered by `due_at` ascending then `id`, `ended` by `updated_at` descending then `id` descending;
    `counts` over the readable milestones within the filters (`wg`, `task`), the same for `state=open` and `state=ended` and for every page:
    `open`, `at_risk`, `overdue` the ones neither reached nor cancelled by their state now, `live` all of them (the length of the open list), `ended` the reached and cancelled ones (the length of the ended list), `all` both - the numbers of "Show all {n}", so no client counts; every count is exact.
    The list counts the pull requests of its open milestones by the state the database keeps in `hub.milestone_pr.state` (migration `20261226105659_milestone_pr_state`), so 500 open milestones of 100 pull requests answer within 100 ms (ADR-1191);
    the ended milestones of a page are counted the same way, a pull request with a mark in `hub.milestone_pr_check` from its link rows (section 3)
- Route: `GET /v1/orgs/{org}/milestones/{milestone}`
  - Request: `limit?` 1–50: only the first rows of each part and of each list of `missing`, with `totals {prs, tasks, items, missing_prs, missing_items}` and `missing_items` (the rows of `missing.items`)
  - Answer: `{milestone, prs: [pr], tasks: [task], items: [item], hidden {prs, tasks}, missing {prs, items}, profiles, item_texts {<item>: <newest milestone.item event>}}`; `missing`: the IDs of the visible pull requests that are not merged and of the items not done, in list order (section 3)
- Route: `GET /v1/orgs/{org}/milestones/{milestone}/prs`, `.../tasks`, `.../items`
  - Request: `limit` 1–50 (default 20), `cursor`
  - Answer: `{prs|tasks|items, total, next_cursor}`, the items with `item_texts`: one page of a part in the order below, `total` its visible rows
- Route: `PUT /v1/orgs/{org}/milestones/{milestone}`
  - Request: `{target?, responsible_id?, event?}` (at least one)
  - Answer: `{milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/cancel`
  - Request: `{}`
  - Answer: `{milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/prs`
  - Request: `{wg_id, epoch, tag}`
  - Answer: `{pr, created, milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/prs/{link}/end`
  - Request: `{}`
  - Answer: `{pr, milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/tasks`
  - Request: `{task_id}`
  - Answer: `{task, created, milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/tasks/{link}/end`
  - Request: `{}`
  - Answer: `{task, milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/items`
  - Request: `{id, event}` (`event`: the sealed `milestone.item`)
  - Answer: `{item, milestone}`; the same ID in the same milestone answers the item, in another one `409 id_conflict`
- Route: `PUT /v1/orgs/{org}/milestones/{milestone}/items/{item}/done`
  - Request: `{done: true|false}`
  - Answer: `{item, milestone}`
- Route: `POST /v1/orgs/{org}/milestones/{milestone}/items/{item}/end`
  - Request: `{}`
  - Answer: `{item, milestone}`

Objects (`contracts/api/objects.json`):

- `milestone`: `{id, org_id, wg_id, responsible_id, target {day, time, zone}, due_at, state, reasons, figures {prs
  {total, merged, open, closed, missing}, items {total, done}, tasks {total}}, reached_at, cancelled_at,
  cancelled_by, created_at, created_by, updated_at}` – `state`, `reasons` and `figures` from section 3 at request
  time.
- `pr`: `{id, wg_id, epoch, tag, task_id, state, added_at, added_by, session_id, link}` with `state` of section 3 and
  `link` the link row as `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` answers it without `watch` and `auto_merge`
  (`{task_id, session_id, linked_by, sealed, created_at, outcome, outcome_at}`, so the client opens repository and
  number with `open_row`), or null when `missing`.
- `task`: `{id, task_id, added_at, added_by, session_id}`; the client reads the task as everywhere.
- `item`: `{id, position, done, done_at, done_by, created_at, created_by}`.

Lists inside `show` are bounded by section 1 and ordered: pull requests not merged first (closed, missing, open),
then merged, each by `added_at`; items by `position`; tasks by `added_at`.

### 8. Session operations

Four types in `agent_hub.operations.types` and `contracts/ops/` (params and result schemas with fixtures in
`contracts/fixtures/ops/`), formal checks in `agent_runner.operations.checks`, executors in the operation area's
`EXECUTORS` (`agent_runner.operations.executors`), the examples in the harness rules (`images/harness/RULES.md`).
The hub does the work when it accepts the
registration, from clear fields of the registration, as for `person.request`; the executor returns the hub's answer
and decides nothing (E-76).
While `milestones` is off the hub rejects the four types with `unknown_type` (check H3).
Rights profile categories (`agent_hub.profiles.model`): `milestone.list` and `milestone.show` READ,
`milestone.link_pr` and `milestone.link_task` WRITE.

- Type: `milestone.list`
  - Params (sealed as every parameter): `{state?: "open"|"ended"}`
  - Clear field of the registration: `milestone_query {state}`
  - Result: `{milestones: [{id, wg_id, due_at, target, state, reasons, figures, linked: bool}]}` (milestones of the task's organization the task owner reads, at most 50, ordered as the route; `linked`: the session's task or one of its link rows is in it)
- Type: `milestone.show`
  - Params (sealed as every parameter): `{milestone_id}`
  - Clear field of the registration: `milestone_query {milestone_id}`
  - Result: `{milestone, prs: [{id, task_id, state, own: bool}], items: [{id, position, done}], hidden}`
- Type: `milestone.link_pr`
  - Params (sealed as every parameter): `{milestone_id, repo, number}`
  - Clear field of the registration: `milestone_link {milestone_id, epoch, tag}` – the session's device computes the tag of the session's own link (`crypto.pr_link_tag` under the workgroup's key, as when it registered the link)
  - Result: `{milestone_id, link_id, created, state}`; `params_invalid` with `reason` `pr_not_linked` when the task has no such link row
- Type: `milestone.link_task`
  - Params (sealed as every parameter): `{milestone_id}`
  - Clear field of the registration: `milestone_link {milestone_id}`
  - Result: `{milestone_id, link_id, created, state}`

Titles and goals stay sealed and are not in the results: the session learns the milestone ID from its instruction or
picks it by date and figures.
A session never unlinks, ticks, edits or cancels; those are acts of people.

How it is carried out (`agent_hub.milestones.operations`, `agent_hub.operations.register`,
`agent_runner.operations.register.milestone_fields`, `agent_runner.operations.executors.milestone_answer`):

- The device computes the tag of `milestone.link_pr` under the workgroup's **current** key and epoch, as when it
  registers a link (`agent_runner.contexts.prlinks`).
  A link row registered under an older epoch is not found and the
  operation fails `pr_not_linked`; a person links it with `agent-platform milestone link-pr`, whose lookup reads every
  epoch.
- A registration without its clear field, or with the field of another type, is `rejected` `params_invalid` (check
  H4b, beside H4a of `person.request`).
- An accepted registration answers the work as `milestone` in the decision (03-api.md section 8.3); the runner keeps it
  in the operation's `checked` and the executor returns it.
  A work the hub refuses is accepted with `{error, reason?}`
  and the executor fails the operation with it: `not_found` (unknown or unreadable milestone), `rights_denied` (the
  task owner is no contributor), `params_invalid` with the reason `pr_not_linked`, `milestone_ended` or
  `other_workgroup`, `limit_exceeded` (a bound); the refused work writes nothing (a savepoint).
  The answer of an accepted
  `milestone.link_pr` or `milestone.link_task` - the link and its state, or the error - is kept in the append-only
  `hub.milestone_operation` (`operation_id` PK, `milestone_id`, `link_id`, `created`, `state`, `error`, `reason`, `at`)
  in the transaction of the registration.
  A repeated registration answers that kept answer and never links again: a
  person may have unlinked the link or cancelled the milestone meanwhile, and the work did succeed.
  A repeated
  `milestone.list` or `milestone.show` reads again as of now (a read writes nothing).
- A session links only its own task (`milestone.link_task` takes no task) and only link rows of its own task (another
  task's row is not found, `pr_not_linked`); no other reason is needed for it.
- The audit row of a link names the session as actor (`main_agent` or `subagent`) on behalf of the registration's
  person; `added_by` is the task owner, `session_id` the session.
  A transition the link records notifies like any
  other; the registration publishes the notification after its commit.

### 9. Web client

Area `web/src/ui/screens/milestones/` (`routes.tsx` with `handle: {feature: 'milestones'}`, `nav.ts` with `hidden`
while the feature is off), the hub calls in `web/src/core/milestones/`, catalogs
`web/src/core/i18n/catalog/milestones.{en,de}.json`, the constant `MILESTONES` beside `WORK_MANAGEMENT` in
`web/src/core/work/features.ts`.
Navigation: category `work` (ADR-642), after "Pull requests".

- Route: `/o/:org/milestones`
  - Page: The overview, the one place of the milestone list: the summary of the hub's `counts` (open, at risk, overdue; at most six figures, C14), then the open milestones by target, at most 10 with "Show all {n}", `{n}` the hub's `counts.live`, or its count of the state a figure chose, which the link keeps (C3);
    each row: sealed title, `StateLabel` of the state, `TimeLabel` of the target (relative and exact, C7), "3 of 7 pull requests merged, 1 of 2 checklist items done" from `figures`, the responsible person.
    "Create" for whoever may (section 5); controls a user may not use are not rendered.
    The filter card (search over the titles shown, workgroup) is closed and takes no height until the magnifier in the head opens it ([06-web.md section 12.3a](../spec/06-web.md#123a-visual-design-dfx-work), "Filter card").
    It is open when the address already names a search or a workgroup; the state a figure chose is no part of it.
- Route: `/o/:org/milestones/all`
  - Page: The full list (`FullListPage`, `WindowedList`, search over the opened titles, sort by target (the hub's order) or by title (sealed, so the page reads the whole list first), filter `state=open|at_risk|overdue|ended` and workgroup as chips with "Reset", C4/C5); the number of each state chip is the hub's `counts.live`, `counts.at_risk`, `counts.overdue` or `counts.ended`.
- Route: `/o/:org/milestones/:milestone`
  - Page: The detail: summary (state with its reasons in words, target, responsible, pull requests merged of total, items done of total, tasks), then "What is missing" (the hub's `missing`, at most 10, "Show all"), then the three sections pull requests, tasks and checklist, each at most 10 with "Show all" and closed by default (what is missing of them stands once, in "What is missing", C6;
    `Disclosure`).
    Actions in an `ActionGroup`; "Cancel milestone" apart from the others, with a confirmation (C13).
    IDs only behind a copy control (C9).
- Route: `/o/:org/milestones/:milestone/prs`, `…/tasks`, `…/items`
  - Page: The full lists of the three sections (C4).
- Route: `/o/:org/milestones/new`, `…/:milestone/edit`
  - Page: The form: title, goal, workgroup (none: the organization), target day, optional time, zone (preset with the browser's), responsible person.

- **Home** (`/o/:org`, the situation view) shows one link line, not a view (E-61): "Milestones: {overdue} overdue,
  {at_risk} at risk, {open} open" from the hub's `counts` of `GET …/milestones?limit=1`, linking to
  `/o/:org/milestones`; hidden while the feature is off or no milestone is open.
- **The task page** names, as links, the milestones its task belongs to (`GET …/milestones?task=`), in the tab
  "Details": the open ones and the ended ones, at most 10 with "Show all {n}", `{n}` the hub's `counts.all` of that
  query (open and ended; the page counts nothing itself).
- **The notification list** shows the three kinds with the sealed title and a link to the detail page.
- Every page shows the hub's answer only and reloads it with the data (`CONTRIBUTING.md`, "The frontend shows what
  the database holds"); the state words come from the catalogs (C8); every new page and link is entered in
  `web/tests/ui/one-place.test.tsx`; no entry is added to `web/e2e/volume/calm-allow.ts`.

### 10. Feature switch

`milestones` in `src/agent_hub/features.json`, one line per environment; in `FEATURES`
(`MILESTONES` in `agent_hub.features`), `KIND_FEATURES` for `milestone.profile` and `milestone.item`, and the web
client's `KIND_FEATURES` (`web/src/core/work/kinds.ts`) with `contracts/vectors/features/kinds.json`.
A switch of its
own, not `work_management`: milestones are no part of the Jira-like design of ADR-906 and go live on their own.
While
it is off: the routes do not exist, the event kinds are no kinds of the hub, the four operation types are unknown,
the job does nothing, the web client hides the pages, the navigation entry, the Home line and the task page's links,
and `agent-platform milestone …` ends with `hub_refused` `reason: milestones_off` before its first request.
The
tables, the stored rows and events stay valid (ADR-906 invariant 10).

### 11. Agent tool

`agent_platform.milestones` (`register(tree)`, added to `agent_platform.registry.MODULES`), group `milestone`; every
command asks the switch first (as `agent_platform.deviceretire`); `--org` may be left out when the user is a member of
one organization only.
It seals and opens `milestone.profile` and `milestone.item` with the user's keys and opens
the pull requests of a milestone with `agent_platform.pulls.open_row`.

```sh
agent-platform milestone create --org <org_id> [--wg <wg_id>] --title "<title>" --goal "<goal>" \
  --target <YYYY-MM-DD> [--time <HH:MM>] [--tz <zone>] --responsible <user_id>
agent-platform milestone list [--org <org_id>] [--wg <wg_id>] [--state open|ended] [--task <task_id>]
agent-platform milestone show --milestone <milestone_id> [--org <org_id>]
agent-platform milestone edit --milestone <milestone_id> [--title …] [--goal …] [--target <YYYY-MM-DD>] \
  [--time <HH:MM> | --no-time] [--tz <zone>] [--responsible <user_id>]
agent-platform milestone link-pr <owner>/<name>#<n> --milestone <milestone_id> [--wg <wg_id>]
agent-platform milestone unlink-pr <owner>/<name>#<n> --milestone <milestone_id>
agent-platform milestone link-task --milestone <milestone_id> --task <task_id>
agent-platform milestone unlink-task --milestone <milestone_id> --task <task_id>
agent-platform milestone item add --milestone <milestone_id> --text "<text>"
agent-platform milestone item done --milestone <milestone_id> --item <item_id> [--undo]
agent-platform milestone item remove --milestone <milestone_id> --item <item_id>
agent-platform milestone close --milestone <milestone_id>        # cancels a milestone that is not reached
```

`link-pr` finds the link row with `pulls.lookup` in the milestone's workgroup (an organization milestone: every
readable workgroup of the organization, `--wg` to choose one); none: `pr_not_linked` with the next step
`agent-platform pr link <pull> --task <task_id>`; several: `invalid_argument` with `reason: ambiguous` and the
workgroups, unless `--wg` names one.
It refuses a pull request the milestone holds already under another link row
(the tool opens the milestone's links and compares repository and number, which the hub cannot).
Each command carries
`words=` for `agent-platform search` (milestone meilenstein ziel termin stichtag frist checkliste …).
The guide
(`src/agent_platform/guide.md`, section "4.
Every command") gains the block **Milestones** with these commands;
`docs/platform/agent-parity.md` gains the rows of the web pages and their commands; 11-agent-access.md names the
commands.

### 12. Tests

- **The state function** (`tests/platform/hub/milestones/test_state.py`): table-driven over the shared vectors
  `contracts/vectors/milestones/state.json` – every rule of section 3 at its boundary: `now` at `due_at - R - 1 ms`,
  `- R`, `due_at - 1 ms`, `due_at`; each pull-request state alone and mixed; merged by outcome and by watch;
  `closed` then reopened; `missing`; an empty milestone; all items done with one pull request open and the reverse;
  latched reached with an item undone afterwards; cancelled over every other state; the reason list and its order.
  The repository has no mutation tool; the vectors take its place: every comparison of the function has a case on
  each side of its boundary and every reason a case where it alone differs, so changing an operator, a constant or
  the order of the rules fails a case.
  Nothing else computes the state, so no second implementation is tested against
  the vectors.
- **Due time** (`test_due.py`): with and without time, a zone east and west of UTC, the day a clock is set forward
  (refused) and back (first occurrence), the bounds of the years, an unknown zone name.
- **Hub integration** on the real PostgreSQL of the suite (`tests/platform/hub/milestones/`, the fixtures of
  `tests/platform/hub/conftest.py`): every route with every right of section 5 (allowed and refused, the read refusal
  `404`), idempotent links, ending instead of deleting (the row stays, a second live link after an end), the bounds,
  `milestone_ended`, `hidden` counts for an unreadable workgroup, a removed link row as `missing`, the audit row of
  every write, no `DELETE` grant (a test runs `DELETE` as the writer and expects the refusal), the keep trigger of
  `row_history` on an untick.
- **Transitions and notifications** (`test_evaluate.py`): the job and a write racing on one milestone record one
  transition and one notification; at risk → open → at risk notifies twice; overdue and reached once each; no
  notification for a recipient who left the organization; the job does nothing while the switch is off; an outcome
  reported through `POST /v1/device/pr-outcomes` reaches the state on the next pass (`test_outcomes.py`: a session's
  device reports its pull request closed, reopened and merged; the job turns the milestone at risk, open and reached,
  one notification per transition to at risk and reached, latched against a later report).
- **Operations** (`tests/platform/hub/operations/`, `tests/platform/runner/operations/`): the four types with the
  registration's clear fields, a link row of another task refused, a subagent's link, the profile categories, the
  formal checks, the contracts and fixtures (`tests/platform/contracts`).
- **The switch**: every route absent, kinds refused, types unknown, job idle while off (the tests of ADR-906 §11
  pattern, `tests/platform/hub/test_features*`).
- **Agent tool** (`tests/platform/runner/` beside the tests of `agent_platform.pulls`): every command against the
  hub of the suite, the switch refusal, `pr_not_linked`, `ambiguous`, the duplicate pull request across link rows;
  `test_agent_parity.py` and the guide tests stay green.
- **Web** (Vitest, `web/tests/`): the pages render the hub's answer only (`web/tests/core/database-truth.test.ts`
  covers the new core module), the switch hides every entry point, the one-place check; the calm guard of the volume
  suite measures every new route at both sizes.
- **End to end** (`e2e/platform/specs/e2e-NN-milestones.spec.ts`, requirement tag of the traceability list): create a
  milestone with one pull request of a task and one checklist item, tick the item, let the GitHub double merge the
  pull request (the double of `tests/platform/doubles/github` and the outcome path of
  `e2e-65-fix-conflicts.spec.ts`), see the state turn `reached`, the notification arrive once and the overview move
  the milestone to the ended list.

## Consequences

- A dated goal across repositories and workgroups has one place, one state and one person who is told.
- The state follows what the platform keeps for linked pull requests; a pull request no task holds must first be
  linked to a task, and a person's link of a closed task keeps its last state (section 3, known limit).
  The hub's reader or its own read settles such a link where section 3 names it (ADR-608 amendment of 2026-12-22).
- Three notification kinds, two sealed kinds, four operation types, twelve audit actions with two read actions and
  one job are added;
  no existing route, command or page changes its behaviour.

## Deviation from DESIGN.md

None.
