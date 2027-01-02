# ADR-1027: Agent programs, provider families and access kinds – one combination per task

Status: Accepted (2026-12-12, owner decision 12.12.2026 on pull request #1027, decisions 1 to 7 below).
Amends
[ADR-538](538-a-runner-is-only-hardware.md) §3, [ADR-021](021-single-agent-software-v1.md),
[ADR-791](791-one-model-and-provider-family-per-session.md) §1 and
[ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2; supersedes the draft ADR-431 of pull request #431,
which never landed.
Built behind the feature switch `multi_agent` (section 8); the runtime of the new programs needs
the central model relay of ADR-538 P3, built in this task by #1028, #1029 and #1030, which land before this pull
request (section 7).
Amended 2026-12-14 (owner decision 14.12.2026, pull request #1069): the second agent program
(`codex-app-server`, family `openai`) runs exactly like the first; this supersedes decision 1 for the family `openai`,
sections 3 and 7 for its credentials, settles open points c and d of section 12 for it and lifts section 13 for it
except the window (section "Amendment (2026-12-14, pull request #1069)").
Amended by pull request #3390: every session type - the window, a task handled by an orchestrator session and the hosted orchestrator included - runs on the first and the second program (section 13).
Statements above that it changes for
`openai` carry the marker "Amended 2026-12-14 for `openai`": the Summary, decision 1 of section 1, sections 3, 6, 7
and 9, rows c and d of section 12, section 13, the first alternative and the second consequence.
It widens the open deviation of rule [E-62](../KONZEPT.md#e-62) to the family `openai` by decision A of 14.12.2026, which the owner's orchestrator chose and reported, with the owner's words „entscheide das selbst“, in the owner's platform-verified instruction of 14.12.2026 (10:05 UTC), limited until ADR-538 P6 and bound by four conditions (amendment, point 2; recorded with pull request #1176).
Amended 2026-12-29 (section "Amendment (2026-12-29, pull request #4288)"): a task the hub chose a program for while nobody had an access goes on with a login of either program, and its next attempt chooses again.
Amended 2026-12-31 (section "Amendment (2026-12-31, pull request #4899)"): a model of a family with one access kind decides the whole combination of a new task, and naming it is the choice of DFX access.

- [KONZEPT](../KONZEPT.md): [E-81](../KONZEPT.md#e-81), [§4 Punkt B1](../KONZEPT.md#k-4-b1), [E-62](../KONZEPT.md#e-62), [E-65](../KONZEPT.md#e-65), [E-73](../KONZEPT.md#e-73), [§5](../KONZEPT.md#k-5)
- Deviates from DESIGN.md: no
- Summary: Next to Claude Code two further agent programs are allowed: Codex (`codex-app-server`, provider family `openai`) and the Antigravity CLI `agy` (`antigravity-cli`, provider family `google`, model Gemini 4 Neon), each by a subscription login of the owner or an API key of the owner.
  A task is pinned at its creation to one combination of agent program, provider family and access kind (taken from the workgroup's default when the creator names none) and keeps it for its whole life - every session, resume, restart, re-placement, failover successor and subagent - without any fallback; a combination that cannot run fails visibly with `combination_unavailable`.
  The keys and logins of the new families never touch a runner device: the central model relay of ADR-538 §3 carries them, so the feature runs only once that relay is deployed.
  *Amended 2026-12-14 for `openai` (section "Amendment (2026-12-14, pull request #1069)"): the second program runs exactly like the first; its keys and logins are owner records under `CK` and take the first program's dual path (relay while one is online, else the direct path through a runner device and the guest's gateway), so it does not wait for the relay; the sentence holds for `google`.*

Decision of the owner, numbered after its pull request (`adr/README.md`).

## Context

- [KONZEPT §4 Punkt B1](../KONZEPT.md#k-4-b1) and [ADR-021](021-single-agent-software-v1.md) allowed Claude Code as
  the only agent software of version 1; [§4 Punkt B6](../KONZEPT.md#k-4-b6) left other agent software optional.
- [ADR-791](791-one-model-and-provider-family-per-session.md) binds every session to one provider family (`claude`,
  `openrouter`) and one model; [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) lets the hub decide the
  model access of every session; [ADR-538](538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62)) takes
  every credential off the runner devices and routes model requests through a central model relay (§3, package P3).
- Pull request #431 by joshuakrueger-dfx (head `7848aa0893e97a51454bbd44c1b212715333da0a`) worked on the integration
  of further agent programs (Codex and a Gemini runtime).
  Its draft ADR-431 never landed, and it did not follow the
  rules decided since (E-62 with ADR-538, ADR-791, ADR-818).
  Pull request #1027 replaces it; section 10 lists what
  was carried over.
- On 2026-12-12 the owner decided the seven points of the next section.
  They are rule [E-81](../KONZEPT.md#e-81) of
  [part B](../KONZEPT.md#teil-b--regeln-und-entscheide-des-auftraggebers), which amends
  [§4 Punkt B1](../KONZEPT.md#k-4-b1) (part A keeps its wording, [part D](../KONZEPT.md#teil-d--pflege) rule 4).

## Decision

### 1. The owner decisions of 12.12.2026

1. **No exception to E-62** (owner decision 12.12.2026, [ADR-538](538-a-runner-is-only-hardware.md)).
   OpenAI and
   Google keys and logins never go through a runner device.
   They are carried by the central model relay of ADR-538 §3
   (package P3).
   The runner never opens, checks, stores or provisions them.
   *Superseded for the family `openai` by the owner decision of 14.12.2026 (section "Amendment (2026-12-14, pull
   request #1069)", point 2): its keys and logins take the first program's dual path.
   It holds for `google`.*
2. **Further agent programs** (owner decision 12.12.2026, [KONZEPT §4 Punkt B1](../KONZEPT.md#k-4-b1),
   [ADR-021](021-single-agent-software-v1.md), R-4.1).
   Codex (OpenAI) and the Antigravity CLI `agy` (Google, model
   Gemini 4 Neon) are allowed agent programs next to Claude Code.
3. **New provider families** (owner decision 12.12.2026, [ADR-791](791-one-model-and-provider-family-per-session.md)).
   `openai` and `google` are provider families separated exactly like `claude` and `openrouter`: disjoint models, a
   binding that never crosses families, `model_not_allowed` for a session served across families.
4. **Google** (owner decision 12.12.2026).
   Gemini 4 Neon runs through `agy`; access by a Google AI Pro/Ultra login
   (`subscription`) or a Gemini API key (`api_key`).
5. **OpenAI** (owner decision 12.12.2026).
   Codex runs by a ChatGPT plan login (`subscription`) or an OpenAI API key
   (`api_key`).
6. **One combination for the task's whole life** (owner decision 12.12.2026).
   A task keeps its combination - agent
   program, provider family, access kind - for its whole life: every session, resume, restart, re-placement, failover
   successor and subagent.
   There is no fallback; the existing fallback settings (`fallback_own_to_dfx`,
   `fallback_operator_to_platform`, the task's consent `model_consent`) do not apply to it.
   A combination that cannot
   run fails visibly with the reason `combination_unavailable`, naming what is missing (section 6).
7. **A default per workgroup** (owner decision 12.12.2026).
   Each workgroup has a default combination (agent program,
   provider family, access kind, model), editable by workgroup admins in the dashboard and by CLI and API.
   A new task
   without an explicit choice takes it at its creation and keeps it.
   A workgroup without an admin-set default has the migrated default: the hub chooses the program and the access of each new task (section 5).

### 2. Identifiers (the specification the code follows)

- Name: Feature switch
  - Values: `multi_agent` in `src/agent_hub/features.json`, one line per environment
- Name: `agent_program`
  - Values: `claude-code`, `codex-app-server`, `antigravity-cli`
- Name: Device runtime feature
  - Values: `agent.codex-app-server`, `agent.antigravity-cli` - announced by a device only with an attested golden that contains the program
- Name: `provider_family`
  - Values: `claude`, `openrouter`, `openai`, `google`
- Name: `access_kind`
  - Values: `subscription`, `api_key`, `platform`
- Name: Credential kinds
  - Values: `openai_api_key`, `openai_subscription`, `google_api_key`, `google_subscription`
- Name: Failure reason
  - Values: `combination_unavailable` with `detail` one of `device_runtime`, `credential`, `relay`, `feature_off`, `subagents`, `profile`, `restore` (the last three: section 13)
- Name: Conflict
  - Values: `409 combination_fixed`

**The allowed combinations** are one table, `agent_hub.agents.combinations`, the single source for the hub, the API,
the CLI and the web:

| `agent_program` | `provider_family` | `access_kind` |
|---|---|---|
| `claude-code` | `claude` | `subscription`, `api_key` |
| `claude-code` | `openrouter` | `platform` |
| `codex-app-server` | `openai` | `subscription`, `api_key` |
| `antigravity-cli` | `google` | `subscription`, `api_key` |

Every other triple is refused (`400 request_invalid`).

### 3. Credentials

- The four credential kinds are records of the owner like the Claude records, **sealed only to the central
  executor's key** (ADR-538 §1, "sealed to the central executor"), never to the platform key of ADR-470 and never to a
  runner device.
- The check of a record, the subscription login and the renewal of its token are **device requests the hub offers
  only to a central executor** (ADR-538 §2, as `credential.check` and `claude.login`).
  A runner device never receives
  them.
- The subscription logins run in the login VMs of the central executor (ADR-538 §2); the login of `agy` and of Codex
  takes the program's own headless or device-code flow where the provider offers one (sources, section 11).
  Until the
  owner decides section 12 b and c, the hub takes no record of `openai_subscription` or `google_subscription` and no
  `model.login` (`409 combination_unavailable`, `detail.reason` `owner_decision_open`).
- *Amended 2026-12-14 (owner decision 14.12.2026, section "Amendment (2026-12-14, pull request #1069)", point 2):
  `openai_api_key` and `openai_subscription` are owner records under the owner's credential key `CK`, exactly like
  `claude_subscription` and `anthropic_api_key`, with the same check, login and renewal; the hub takes
  `openai_subscription` and its login, and `owner_decision_open` no longer applies to `openai`.
  The bullets above
  hold for `google_api_key` and `google_subscription`.*

### 4. Contract: API and CLI

- `POST /v1/tasks` takes the optional fields `agent_program`, `provider_family`, `access_kind` - all three or none -
  and `model_id`.
  Absent: the workgroup's default (section 5) is taken at creation.
  A triple outside the table of
  section 2, a partial triple, or a model that does not belong to the combination: `400 request_invalid` with the
  pointers.
  The detail of every `409 combination_unavailable` of the API has the one key `reason`.
- Every task answer of a pinned task carries `combination {agent_program, provider_family, access_kind, model_id}`;
  a task without a pin (created before the migration or while the switch was off) carries none.
- No request changes `agent_program`, `provider_family` or `access_kind` after creation: a write that would change one is
  refused with `409 combination_fixed`.
  The hub alone chooses them again in one case (section "Amendment (2026-12-29, pull request #4288)").
  The model may change only inside the pinned combination, else `409
  combination_fixed` (ADR-791 §8: it serves the next main session).
- `GET /v1/workgroups/{wg}` carries, while the switch is on, `agent_default {agent_program, provider_family,
  access_kind, model_id, set_by, set_at}` and `agent_combinations` (the rows of the table of section 2).
- `PUT /v1/workgroups/{wg}/agent-default` sets the default; only a workgroup admin - in the rights vocabulary of
  03-api.md §3, which has no right of its own for a workgroup admin, `wg:write` together with `org:admin`; audited.
- Agent tool: `agent-platform workgroup agent-default show|set --program <p> --family <f> --access <k> [--model <m>]`.

### 5. The workgroup default and its migration

- Every workgroup has exactly one default combination.
  **The reading of owner requirement 7, "their current access"
  (decision of the main session of this task, 12.12.2026):** no existing member may lose the access they run on
  today.
  One access kind per workgroup would do that (a member on their own API key, or on DFX access, in a workgroup
  whose others hold subscriptions).
  So the hub migration writes no row: the **migrated default** is **the creator's current access**, which the hub resolves at a task's creation over the first and the second agent program alike and stores with the task, which then never changes it (requirement 6 holds per task).
  How the program is chosen is the section "One choice across both agent programs" below.
  `GET /v1/workgroups/{wg}` shows the migrated default as `agent_program` `auto` with `provider_family`, `access_kind` and `model_id` null.
  A new workgroup has the
  same default.
- An admin-set default names an explicit combination with its access kind; a task takes it at its creation and stores
  it.
  A later change of the default changes no existing task.

#### One choice across both agent programs

The accesses of the first and of the second agent program are treated the same: they take part in one choice, by the rules of the access decision ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md)), implemented in `agent_hub.agents.choice`.

- **When the hub chooses**: for a new task that names no combination in a workgroup without an admin-set default.
  A task a session captures with `task.capture` is such a task: it is pinned at its creation like one captured with `POST /v1/tasks`.
  An admin-set default is checked for it as for every new task: a default whose model the catalog no longer has is refused.
  A repeated registration captures nothing anew and gets its first answer, whatever the default says since.
  A combination a person names and an admin-set default stay as they are.
  A `model_id` the request names decides the program by its family; the person's default model in the settings is a preference inside the first program's catalog and decides no program.
- **The access kind** follows the creator's preference.
  For `auto` it is a subscription when a device opens an own one of either program, else an API key when a device opens one of either, else a subscription when one of the organization serves its sessions, else DFX access when the organization holds a DFX key, else the kind of what the creator holds.
  An own access of either program that no device opens serves nothing, but still needs the crossing `fallback_own_to_dfx`.
  Without it the task takes the kind of that access and waits for it; it goes neither to a subscription of the organization nor to DFX access.
  A new task has no consent of its own yet, so the setting alone decides.
  A task that runs only the first program keeps the same rule: an own access of the second program bars DFX access without the crossing.
  DFX access exists for the first program only.
- **The subscription**: the rule of [KONZEPT E-73](../KONZEPT.md#e-73) decides among the free ones, then the fewest placements, then the smallest ID.
  Own subscriptions and the organization's take part under the same crossing rule for both programs.
  A used-up, deferred or refused subscription yields to a free one of the other program.
  So does one that refuses the model the session would run on it, until that refusal ends: the role model of the task's handling where the program allows it, else the creator's default model where it does, else the program's default.
  A session of the second program never runs the creator's default model, and without a named one it runs its family's default by name, so a refusal of that one counts.
  A used-up subscription is free again at its own release, whatever model it refuses.
  A used-up week of that model's family uses up a subscription of the organization as well, and an own one only when the model is required, as one a subagent's parent is bound to is.
  The selection figure is the one for that model too, all as in the access decision.
  While none is free, the one released first decides; one with an unknown release comes after every known one, then an own one that cannot serve now.
  A subscription its owner released for the operator's pool takes part like every other one of the organization while the platform log grants the pool; a token file of a device takes no part ([ADR-538](538-a-runner-is-only-hardware.md)).
- **The API key**: an own key of either program counts alike; of two the one with fewer live sessions wins.
- **A tie favours no program**: it goes to the access with the fewest placements, then to the smallest ID of the record.
- **Only what can run takes part**: an access counts only while a device of the workgroup runs its program and opens its record - an online one, or any while none is online.
  One and the same device has to do all of it, also admit the accesses of the organization an admin's private one is served by ([ADR-1907](1907-an-admins-private-organization-uses-the-organizations-accesses.md)): two devices that each do a part of it run no session.
  This holds for own and shared accesses of both programs alike.
  An own subscription no device opens keeps the organization's subscriptions away without the crossing, by the rule of the access decision's walk.
  One its provider refused or that needs a login does not, whether a device opens it or not: that is asked before the device is, as in the walk ([ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md)).
  For a window of the agent tool a device runs the second program only when it announced `program.sessions` as well, because an older one has no terminal of that program.
  While the workgroup has no device at all, the own accesses of both programs count, each judged by its own limits and its reading.
  A subscription of the organization counts only when the hub's verdict verifies its record, for both programs and for the access kind alike, because the access decision places no session on another one.
  A verdict can hold for platform devices alone or for the other ones alone; then the subscription counts for exactly the devices it holds for (`choice.Access.where`), as in the placement.
  The choice reads exactly the records the walk of that decision reads: one an organization owns serves it only while its use names it, for both programs, and one a person released counts for both, of the second program while a device opens it ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-27, point 7).
  Without any access that takes part the task gets the first program, and the choice is made again once there is one (section "Amendment (2026-12-29, pull request #4288)").
- **Tasks created before the first placement**: a task the hub chose a program for keeps the access that won (`hub.task_combination.access_key`).
  Until its first session is placed it counts as one placement on that access; from then on its placement counts, so neither a retry nor a placement that ended counts twice.
  A captured task without a session does not count.
  The choice of a task that starts holds the locks of the access decision until its task is stored: the audit lock, then the access lock (`access.lock_placements`, [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 4).
  So choices and placements at the same time are made one after the other, and the second one counts what the first one assigned (#5737).
  A subagent's choice and the one for the task the hub creates to repair a red branch ([ADR-4983](4983-the-hub-orders-the-repair-of-a-red-branch.md)) run under the audit lock their callers hold, which a creation holds while it chooses, so they count each other too.
  They take no access lock, because the placement lock their callers take later comes before it ([ADR-2964](2964-a-placement-never-waits-for-the-audit-lock.md)); they miss only the placement of a waiting session that did not commit yet.
- **The third program** is only ever named, never chosen.
- **What is stored**: `hub.task_combination.by_hub` says whether the hub chose the program among both; it is false for every task created before the column and for a task whose program a person, an admin or a named model decided.
  `hub.task_combination.model_by_default` says whether the task's model came from the admin-set default, so a repeated request without a model stays the same request after the default changed.
- **What a client offers**: `agent_program_choice` of `GET /v1/workgroups/{wg}` says that the hub makes this choice.
  Only then a client offers the models of both programs for a task without a combination, also while the stored default names the third program.
- **Subagents**: a subagent that names no model, of a task with `by_hub`, takes part in the same choice with the access kind of its task, at every depth.
  *Amended 2026-12-30 ([ADR-4487](4487-review-1-runs-the-implementers-agent-program.md)): one with the profile `review` is a Review 1 and takes no part; it runs the implementer's program.*
  It runs the other program only when that one's access wins this choice - for a task on a subscription the better free subscription, for a task on an API key the key with fewer live sessions - and a device that can use that access can take the child now; otherwise it runs its task's program.
  A device whose runner refused that access, or that does not open it, never takes the child, its parent's device included.
  The same choice decides each next attempt of such a subagent, at once and from the queue, among the accesses of its program and the devices with room for it now; while only a device without room, a closed one or one that is offline can use an access, the attempt waits.
  When no device of the workgroup could ever use one, the next attempt runs its task's program, and one that waited already is placed as before, so its start names the missing access.
  Only the devices whose runner takes a next attempt (`subagent.retry`, the parent's own one with `subagent.beside`) count for that, and the choice is made among the accesses they open: an access only another device opens never keeps the attempt waiting, nor does it hide one of theirs.
  Neither program is a default there: without a free access of the other program the subagent stays with its task's.
  Its combination is stored in `hub.session_combination` and is read before the task's at every place.
  A subagent that names a model of its task's family runs that model, in either program.
  A task whose program was decided by a person, an admin or a model keeps it for its subagents.
  So does a task of a test workgroup: its sessions share the one VM of the task ([ADR-112](112-test-workgroup-vm-per-task.md)), and a VM holds the sessions of one program ([ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md)).
  For the same reason a reviewer of the other program is denied there ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), amendment of 2026-12-27).
- **A session keeps its program**: a restart, a resume, a recovery and a failover successor continue a checkpoint, which belongs to one program.
  This is the same for both programs.

### 6. Pinned for the task's whole life, and placement

Amended by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) for one case: the Review 2 subagent of a first-program task that names the preferred Review 2 model of an accepted program runs that program with its own combination; every other session keeps the task's pin, except a subagent of a task whose program the hub chose (section 5, "One choice across both agent programs").
Amended by [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md) section 2: that reviewer exists only while the preferred model is in effect, that is while every device the hub gives gate work also takes the decision.

- The combination is stored with the task and copied to every session of it: main sessions, resumes, restarts,
  re-placements, failover successors (`failover_of`) and subagents.
  A subagent request that names another program,
  family or access kind is refused; a model of the pinned family is allowed (ADR-791 §2).
  A subagent of a task whose program the hub chose may get a combination of its own (section 5), and its own successors keep that one.
- ADR-791's binding holds as before; the pinned family is the family it binds to, and the hub's decision of ADR-818
  walks only the pinned access kind.
- **The program reaches the guest.**
  `GET /v1/device/state` names the pinned program of every session of the task
  (`sessions[].agent_program`); the runner names it to the guest on every start and resume, also of a restart, a
  failover successor and a subagent (the guest's `agent_program`, left out for `claude-code`, which is the guest's
  absent).
  The guest runs exactly that program or refuses with `combination_unavailable` (the runner ends the session
  with that reason); a resume whose program differs from the one the sandbox was created with is refused
  (`id_conflict`).
  A golden from before this decision refuses the unknown field: nothing falls back to the first
  program.
- **A child its parent's device starts** begins before the next device state lists it.
  The answer of its registration therefore names its program (`child_program`) to a runner that announced the feature `child.program`.
  A child of another program than the first one stays on its parent's device only where the runner announced that feature; from an older runner it goes to another device, waits for one or is denied.
  The next attempt of a refused child whose program the hub chose keeps that program and starts from the device state, which names it: on another device that runs the program, or on its parent's once that runner takes a child placed later (`subagent.beside`, [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md)).
  Where no such device could ever start it, the attempt is an ordinary child of the task.
- **Placement rule.**
  A session of a task whose program is not `claude-code` is placed only on a device that announces
  the runtime feature of that program (`agent.codex-app-server`, `agent.antigravity-cli`).
  This holds at every place
  that places a session: creation, retry, follow-up prompt, transition, reschedule, wake, a capacity move and the
  failover sweep (which then logs `combination_unavailable` `device_runtime`).
  A test run or CI check handed off a
  device runs no agent program and is handed without the rule.
  A device announces the feature only with an attested
  golden that contains the program.
- **No device for the program: the session waits.**
  While no device of the workgroup announces the program's runtime,
  the session is not placed and does not fail: it stays `requested`, its task waits with the scheduling reason
  `combination_unavailable` (category waiting for device), and the session is shown with the reason
  `combination_unavailable` and `combination_detail` `device_runtime`.
  It is placed as soon as a device announces the
  runtime.
  Only a guest that refuses the start (a device whose golden lost the program) fails it with that reason.
- **What the further programs do not run yet** (section 13).
  A subagent of a task pinned to the second or the third
  program (`subagent.request` is `rejected` `combination_unavailable`, detail `subagents`), a session with a rights
  profile (detail `profile`) and a re-placement that continues another session from its checkpoint - a successor after
  a device failure or a move (detail `restore`) - are refused by the hub before any device is asked: the order of
  such a session names no access, and the runner ends it with `combination_unavailable` and that detail, never
  `sandbox_failed`.
  The guest refuses the same starts with the same cause should one come.
  *Amended 2026-12-14 for
  `openai` (amendment, point 1): this holds for the third program only.*
  Amended 2026-12-14 (owner decision 14.12.2026, pull request #1072): these three refusals hold only for the third
  program (`antigravity-cli`).
  A task pinned to the second program (`codex-app-server`) runs subagents (a new session
  of the same program at depth + 1, `combinations.FULL_PROGRAMS`), sessions with a rights profile and the successor
  that restores a checkpoint like a task of the first program (section 13).
- **No fallback.**
  When the combination cannot run, the session fails with `combination_unavailable` and its `detail`:
  `feature_off` (the switch `multi_agent` is off), `credential` (the owner has no record of the pinned kind for the
  family), `relay` (no central model relay serves the session, section 7), `subagents`, `profile` or `restore` (above);
  `device_runtime` names the session that waits for a device (above).
  The task page and `agent-platform task show`
  name the missing part.
  Nothing is tried on another program, family or access kind.
  After `credential` the task continues by itself once its owner stores a record of the pinned kind, for both agent programs alike (ADR-079 section 4).
  A task whose program the hub chose and that never worked continues with a record of either program and is chosen again (section "Amendment (2026-12-29, pull request #4288)").
- **What the hub decides for these sessions** (rule E-76, `agent_hub.agents.programs`): the model a session runs (the
  first one of the family's table among the model a subagent's request names, its owner's setting for subagents and the
  task's model, else the family's named default model, `FAMILY_DEFAULTS`; none - the program's
  own default - only for a family without a named default, amendment of 2026-12-13), the family's allow-list with
  each model's context window, and the tool lists of the program (the kinds a permission request may be allowed for, the built-in
  tools switched off).
  `GET /v1/device/state` names them in `sessions[].program`; the runner carries the model and the
  list into the relay form of the provisioning and the tool lists into the guest's start (`tools`); the guest refuses a
  start without them (`decision_missing`) and checks only each location of a request against its policy.

### 7. Access order of the new families and the relay dependency

- For `openai` and `google` the access order of [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2 has
  exactly one route: `relay`, with the pinned access kind and the owner's credential record of the matching kind.
  No
  own key on a device, no organization subscription, no operator pool, no platform access.
  *Amended 2026-12-14 for `openai` (owner decision 14.12.2026, section "Amendment (2026-12-14, pull request #1069)",
  point 2): its access takes the first program's dual path - the relay while a relay is online (ADR-538 §3a,
  "Rollout"), the direct path otherwise - and the hub walks the pinned access kind as for the family `claude`.
  The
  sentence above and the failure `combination_unavailable` `relay` hold for `google` only.*
- The fields and the route are part of the API contract in [03-api.md](../spec/03-api.md) §4.6.8.
- **The relay is built in this task, in three pull requests before this one** (owner decision 12.12.2026: the scope
  of the closed pull requests #944 and #945 is part of this task; they are not continued):
  - #1028 (branch `adr-538-p2-central-executor-live`): package P2 of ADR-538, the central executor live;
  - #1029 (branch `adr-538-p3-guest-boot-key-v2`): P3 part 1, the guest's boot key, to which a session grant is
    sealed;
  - #1030 (branch `adr-538-p3-central-model-relay`): P3 part 2, the central model relay of ADR-538 §3 with a generic
    credential interface per provider family.
- **Order of landing:** #1028 and #1029 first (in either order), then #1030, then #1027.
  This pull request builds on
  the relay of #1030 and merges after it.
- **The new families plug into the relay's interface per family**, section 3a of
  [ADR-538](538-a-runner-is-only-hardware.md) as #1030 added it ("The interface for further families").
  There a
  family is one entry of the relay's registry (`agent_runner.relay.families.FAMILIES`) with exactly one *wire* (the
  HTTP protocol between the program and the provider, `agent_runner.relay.wires`) and, per access kind, an *injection*
  (credential kind, upstream setting, headers).
  Grant check, order, credential resolution, streaming and reporting are
  the relay's and the same for every family.
  The entries and wires of the two new families are
  `agent_runner.relay.program_families`, which registers them in `agent_runner.relay.families`. #1030 reserved the
  rows this decision builds against:
  - `openai`: wire `openai-responses`, route `POST /v1/responses`; `api_key` → `openai_api_key` → `Authorization:
    Bearer <key>`, upstream `MODEL_UPSTREAM_OPENAI`; `subscription` → `openai_subscription` → `Authorization: Bearer
    <access token>` plus the account header the record names, upstream `MODEL_UPSTREAM_OPENAI_SUBSCRIPTION`;
  - `google`: wire `gemini`, routes `POST /v1beta/models/{model}:generateContent`, `:streamGenerateContent`
    (`alt=sse`), `:countTokens`; `api_key` → `google_api_key` → `x-goog-api-key: <key>`, upstream
    `MODEL_UPSTREAM_GOOGLE`; `subscription` → `google_subscription` → `Authorization: Bearer <access token>` and the
    project the record names, upstream `MODEL_UPSTREAM_GOOGLE_SUBSCRIPTION`.

  This pull request adds the two registry entries and their wires (`agent_runner.relay.program_families`, for the
  API keys; the subscription rows stay reserved until the owner decides) and the guest gateway's routes for them; it
  changes neither the relay's design, the grant nor the protocol of ADR-538 §3a.
  Since the amendment of 2026-12-14 the row `openai` serves both access kinds from the owner's records under `CK`,
  opened as the first program's own records (ADR-538 §3a, row `openai`); only the row `google` opens records sealed
  to the central executor.
  The guest's gateway reaches the relay
  at `<relay>/<wire>` with the session grant, so the program inside the VM is pointed at the gateway (section 9) and
  never holds a provider credential.
  The renewal of a short-lived subscription token is the central executor's
  (ADR-538 §3a), never the relay request's.
  Whether the subscription upstream of the row `google` is allowed and
  technically reachable this way stays open (section 12, points a and b).
  For the row `openai` it is decided (section
  12, point c, amendment of 2026-12-14; the owner confirmed on 2026-12-16 that subscription logins of the second
  program are wanted, not only an API key): the relay injects the owner's `openai_subscription` from the record under
  `CK`, with the login's account, to the direct path's upstream.
- Until the relay of #1030 is deployed, or while it serves no family of the pinned combination, the hub fails every
  start of a session of the new families with `combination_unavailable`, `detail` `relay`.

### 8. The feature switch

`multi_agent` in `src/agent_hub/features.json` (one line per environment).
Off: everything
behaves as before this decision: a request that names a combination other than `claude-code` with `claude` or
`openrouter` is refused with `409 combination_unavailable` `feature_off` (never silently changed), a task of such a
combination that exists already fails its next start the same way, and no device is asked for a runtime feature.

### 9. The runtimes in the guest

- Codex runs as its app server (`codex app-server`).
  `agy` runs as its Agent Client Protocol server (`agy acp`:
  JSON-RPC of ACP version 1 over stdin and stdout, added in CLI 1.5.0), not in the headless mode `agy -p`: the
  guest's driver starts one `agy acp` process per session and keeps one ACP session open for its whole life, so every
  prompt of the session is a turn of the same conversation, and an interrupt is the protocol's own cancel of the
  running turn (`session/cancel`), not the end of a process.
  The process runs in the session's workspace as working
  directory, with `--disable-telemetry`, and signs in with the method `gemini-api-key` (the environment's
  `GEMINI_API_KEY`, here the session's gateway token, never a provider key).
  Both programs are pinned per golden
  image with their automatic update switched off, inside the session sandbox of
  [ADR-008](008-session-isolation-in-shared-vm.md) under the acceptance [ADR-021](021-single-agent-software-v1.md)
  requires of every agent program (amended there): both layers of ADR-008 (the program's own tool restriction and
  hooks or an equivalent the guest enforces, and the OS sandbox: own UID, systemd hardening, Landlock with exec of the
  program's binary only, egress only to the guest's port 7700), its own run of the attack suite (ATK) as a gate for
  the program and for every upgrade of it, an `AgentDriver` implementation of its own, and no credential in the VM.
- Each program's model endpoint is the session gateway of the guest (05-runner.md §10.2), whose upstream is the
  central model relay; the gateway's allow-list holds the pinned family's models only.
  Codex is pointed at it by a
  user-level model provider (`model_provider`, `[model_providers.<id>] base_url`), `agy` by `GOOGLE_GEMINI_BASE_URL`
  with `modelProvider` `gemini` (sources below); the credential the program sends is the session's gateway token, never
  a provider key.
  *Amended 2026-12-14 for `openai` (amendment, point 2): the gateway's upstream for the second program
  is the relay while one is online, else the family's upstream with the record the runner provisioned (direct path);
  "no credential in the VM" then means none in the program's sandbox (amendment, point 5.2).*

### 10. Carried over from #431

Pull request #431 by joshuakrueger-dfx (head `7848aa0893e97a51454bbd44c1b212715333da0a`) is closed by #1027.
Its draft
ADR-431 never landed and is superseded by this decision.
Carried over, each named in its commit ("Carried over from
#431 by joshuakrueger-dfx."): the guest-side parts that drive the Codex app server and map its events onto the
session's event stream, the driver structure for a further program, and their tests, where they fit this decision; the
commits name each part.
Not carried over: any provisioning, check or storage of a provider key or login on a runner
device (against E-62), any fallback between programs, and the Gemini CLI as the Google runtime (it no longer serves consumer plans, sources).

### 11. Sources and open points

The official sources and what they say are recorded in the section "Sources" below.
The open points of section 12 are
the owner's and are not decided here; each is applied in its most restrictive reading until the owner decides.

### 12. Open points for the owner

- a
  - Question: May a Google AI Pro/Ultra login (`google` / `subscription`) serve sessions of the platform at all?
    Google's FAQ permits the unmodified `agy` through its supported interfaces - the Agent Client Protocol (`agy acp`, the mode of section 9), headless mode, as a tool or subagent of another harness - but forbids repurposing the harness as a raw model proxy and sharing or pooling individual entitlements across users.
  - Applied until decided: A login serves only its owner's own tasks; no pooling, no organization subscription of this family.
- b
  - Question: Can the relay carry a Google AI Pro/Ultra login technically?
    `GOOGLE_GEMINI_BASE_URL` redirects only the Gemini API path (`modelProvider` `gemini`, API key); a signed-in `agy` sends its requests with the account session to Google's own service.
    Carrying the login through the relay would need the token in the VM (against decision 1) or a relay that speaks that service's protocol.
    The row `google` of ADR-538 §3a (#1030) injects a Google access token on the `gemini` wire to `MODEL_UPSTREAM_GOOGLE_SUBSCRIPTION`; whether a Google AI Pro/Ultra login is served there is not documented by Google.
  - Applied until decided: Refused until the owner decides: a task pin or workgroup default `google` / `subscription`, `PUT /v1/me/model-credentials/google_subscription` and a `model.login` are `409 combination_unavailable` with `detail.reason` `owner_decision_open`; a task pinned before fails with `combination_unavailable` `relay`.
    `google` / `api_key` is the path of the first relay.
- c
  - Question: May a ChatGPT plan login (`openai` / `subscription`) be used through a central relay under OpenAI's terms?
    The documents allow ChatGPT sign-in through an LLM proxy (`requires_openai_auth`), but then Codex itself sends the ChatGPT token, which would put it in the VM.
    A relay that injects it must hold the login and call the ChatGPT-side service for Codex, as the row `openai` of ADR-538 §3a (#1030) foresees with `MODEL_UPSTREAM_OPENAI_SUBSCRIPTION`.
  - Applied until decided: **Decided 2026-12-14** by the owner's requirement of 12.12.2026 (decision 5) and the parity decision of 14.12.2026: allowed like a Claude subscription; the gateway or the relay injects the token, never the program (section "Amendment (2026-12-14, pull request #1069)", points 3 and 5).
- d
  - Question: Are the logins of both programs (`agy` interactive sign-in, `codex login --device-auth`) allowed from the central executor's login VMs on behalf of the owner?
  - Applied until decided: Built as device requests of the central executor (section 3); used only after the owner's decision.
    **Decided 2026-12-14 for the second program**: its login takes the first program's login path (same amendment, point 2); open for `agy`.
- e
  - Question: Gemini 4 Neon's effort: which of `gemini-4-neon-low`, `-medium`, `-high`, `-xhigh` is the family's default model?
  - Applied until decided: `model_id` null: the program's own default (Medium, `gemini-4-neon-medium`, by Google's model page).
- f
  - Question: Does `agy acp` of the pinned binary honour the effort setting (the `-low` … `-xhigh` model IDs or `--effort`), the switch-off of its automatic update and the telemetry setting (`--disable-telemetry`), and does it support `session/set_model` for a change of model inside the pinned family?
    Google's ACP page lists the flags, but not how they act in an ACP session.
  - Applied until decided: To be checked against the pinned binary before a device announces `agent.antigravity-cli` (part of the sandbox acceptance of ADR-021); where one is not honoured, the driver ends the ACP session and starts a new one with the new model, and the golden blocks the update and telemetry endpoints by its egress rule (only port 7700).

### 13. Tasks that do not run the third agent program

*Amended by pull request #3390: every session type runs on the first and the second program, by the same commands and routes (last list of this section).
What the older paragraphs of this section say of the second program no longer holds.*

*Amended 2026-12-14 (owner decision 14.12.2026, section "Amendment (2026-12-14, pull request #1069)", point 1): for
the second program this section is lifted except the window (`start: true`), which stays a follow-up.
Both paragraphs
below hold for the third program.*

The hosted orchestrator, a captured task, an analysis, a window of the agent tool (`start: true`, [E-56](../KONZEPT.md#e-56) and
ADR-544: the person attaches to the first program's terminal and types) and a session that becomes the main
orchestrator run only `claude-code` for now: the orchestrator's second MCP server is wired for the first program only,
and a window is that program's terminal.
A request that names another program for such a task is `400
request_invalid` at `/agent_program` (as #431 did); the hosted orchestrator was never pinned at all until pull request #3390.
A workgroup
default of a program such a task does not run does not apply to it: it takes the creator's current access (section 5) among the programs it runs, with the program's default model (`agent_hub.agents.defaults.within`).
A session of a task pinned to another program never becomes the main
orchestrator (`409 orchestrator_unavailable`, reason `program`).

Inside a task pinned to the second or the third program, three kinds of session are not run yet, because these
programs have no subagent of the platform, no rights profile in their tool restriction and no restore of a
checkpoint into a new sandbox: a subagent (`subagent.request` is `rejected` `combination_unavailable`, detail
`subagents`), a session with a rights profile (detail `profile`), and a re-placement that continues another session
from its checkpoint - the successor after a device failure or after a move off a device short of room (detail
`restore`).
The hub refuses them before any device is asked (section 6); a follow-up session on the same device that
resumes nothing is not affected.

Amended 2026-12-14 (owner decision 14.12.2026, pull request #1072): the second agent program runs exactly like the
first.
What this section limits holds now as follows:

- **Captured tasks and analyses** run the first and the second program (`combinations.FULL_PROGRAMS`); the third
  program they name is `400 request_invalid` at `/agent_program`, and a workgroup default of the third program gives
  them the creator's current access chosen among the first and the second program (`agent_hub.agents.defaults.within`).
- **The main orchestrator**: a session of a task pinned to the first or the second program may become it; the second
  program's configuration carries the orchestrator's second MCP server while its session is the claimed orchestrator.
  Only a task pinned to the third program keeps the reason `program`.
- **Subagents, rights profiles, restore and the failover successor** run in tasks of the first and the second
  program: a subagent is a new session at depth + 1 of the task's program or of the one the hub chooses for it (section 5), a rights profile narrows the second
  program's platform tools exactly as the first program's `--disallowedTools`, and the checkpoint of a session of the
  second program is the rollout of its thread, sealed, restored and continued (`thread/resume`) through the same path
  as the first program's checkpoint (`agent_kind` `codex-app-server`; it is restored only into a session of the same
  program).
  The details `subagents`, `profile` and `restore` remain only for the third program.

Amended by pull request #3390: every session type runs on both programs, so the only program section 13 still limits is the third one.

- **A window of the agent tool** (`start: true`) runs the first and the second program: both have a terminal in the guest ([ADR-544](544-window-ssh-tmux-attach.md), "Both agent programs").
  The third program it names is `409 combination_unavailable` with the reason `terminal_window`, and a workgroup default of the third program gives it the creator's current access chosen among the first and the second program (section 5).
- **A task handled by an orchestrator session** runs the first and the second program ([ADR-1012](1012-task-handling-to-do-session-or-orchestrator.md) section 7 (b)); the third program it names is `400 request_invalid` at `/agent_program`.
- **The hosted orchestrator** runs the first and the second program on the subscriptions of an organization of its owner ([ADR-320](320-hosted-orchestrator.md) section 1).
  A request for it takes only the access kind `subscription` (`400 request_invalid` at `/access_kind`).
  The access kind of a pin decides nothing for it: on neither program does it run on an API key, and which of the organization's subscriptions serves it is decided by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 2.
  A request that names no combination takes the default of its workgroup when that is a subscription of the first or the second program, else the program of the model it names.
  Without either, the hub compares the subscriptions of both programs in the organizations of its owner by one rule for both (`agent_hub.agents.hosted_choice`): among the free ones the rule of [KONZEPT E-73](../KONZEPT.md#e-73) decides, and while none is free the one released first.
  A tie favours no program: it goes to the subscription with the fewest placements, then to the smallest ID of the record.
  The second program chosen like this is pinned; the first one needs no pin, because a hosted orchestrator without one walks the subscriptions of the first program.
  While no organization of its owner has a subscription its owner's own accesses decide, and one that found no access and never worked is chosen again (section "Amendment (2026-12-29, pull request #4288)", points 6 and 7).
- **Devices.**
  A window and a hosted orchestrator of the second program go only to a device whose runner announced `program.sessions`; without one the session waits with `combination_unavailable` (`device_runtime`), as it does without the program's runtime.
  A subagent of such a session is of neither type: its first placement and every next attempt ask only for its program's runtime (`agent_hub.scheduler.load.inputs`, `child`).
  The device state names the guest change a window needs (`guest_change`), and the runner starts it only in a VM whose guest holds it.
- **The web app.**
  A task of the second program has the first program's terminal tab (`?tab=terminal`, 06-web.md §5.2a) under its own name, and a task started on it, an analysis and the orchestrator's page open there; only a task of the third program opens the chat instead.

## Sources

Read 2026-12-12; official pages of the providers only.

**Google (Antigravity, `agy`)**

- [Gemini 4 Neon in Google Antigravity](https://antigravity.google/blog/gemini-4-neon-in-google-antigravity/) (blog,
  2026-11-18): Gemini 4 Neon in the Antigravity app, the Antigravity CLI `agy` and the IDE extensions, for paid Google
  AI Pro and Google AI Ultra subscribers (and enterprises through Gemini for business); context window up to 512K
  tokens.
- [Choose a model](https://antigravity.google/docs/models/): not on the Free and Plus plans; thinking levels Low,
  Medium (the default), High and Extra, in the CLI the model IDs `gemini-4-neon-low`, `gemini-4-neon-medium`,
  `gemini-4-neon-high`, `gemini-4-neon-xhigh` (`--model` or `--effort`); `agy models` lists the IDs an account may
  use.
- [Changelog](https://antigravity.google/docs/changelog/): CLI 1.5.12 added Gemini 4 Neon for a `GEMINI_API_KEY`;
  CLI 1.5.13 added it for Application Default Credentials (`AGY_ADC_AUTH`) and enterprise model gateways (gateway URLs
  must be `https://` unless on the same machine).
  The golden pins `agy` 1.5.13 or later.
- [Choose your Antigravity](https://antigravity.google/docs/overview/) and
  [Authenticate](https://antigravity.google/docs/install/): sign-in with a Google account (Google AI Pro/Ultra), a
  Gemini API key (`{"modelProvider": "gemini"}` in `~/.gemini/antigravity-cli/settings.json` plus `GEMINI_API_KEY` in
  the environment; the variable alone has no effect; requests then go directly to the Gemini API without an account
  session) or ADC.
- [Agent Client Protocol (ACP)](https://antigravity.google/docs/cli/acp/) and [CLI
  commands](https://antigravity.google/docs/cli/reference/): `agy acp` starts the ACP stdio server (ACP protocol
  version 1, JSON-RPC over stdin and stdout, launched by the client as a subprocess with the project directory as
  working directory); authentication methods `oauth-personal`, `oauth-business`, `gemini-api-key` (reads
  `GEMINI_API_KEY`), `agent-platform`, `terminal-login`, else `Authentication required` (code -32000); flags
  `--add-dir`, `--agent`, `--sandbox`, `--dangerously-skip-permissions`, `--process-per-session`, `--ide-mcp-port`,
  `--login`, `--log-file`, `--disable-telemetry`.
  The [Changelog](https://antigravity.google/docs/changelog/) names
  CLI 1.5.0 as the release that introduced `agy acp`.
- [Headless mode](https://antigravity.google/docs/cli/headless/): `agy -p` runs once and exits, `--output-format`
  `text`/`json`/`stream-json`; it uses cached credentials and exits with an error instead of a prompt when not signed
  in.
  Not used by this decision (section 9): one process per prompt keeps no open session and has no interrupt of a
  running turn.
- [Settings](https://antigravity.google/docs/settings/): `GOOGLE_GEMINI_BASE_URL` sends model requests to another
  Gemini-compatible endpoint, in the CLI only.
- [FAQ](https://antigravity.google/docs/faq/): running the unmodified harness through its supported interfaces is
  permitted, including wrapping it with a third-party user interface via the Agent Client Protocol, headless use and
  use as a tool or subagent of another harness; repurposing it as a raw model proxy for an external agent loop and sharing, pooling or
  reselling individual entitlements across users are not (open point a).
- Gemini CLI: Google's announcement [Transitioning Gemini CLI to Antigravity
  CLI](https://github.com/google-gemini/gemini-cli/discussions/27274) and the notice of 18.06.2026 [Gemini CLI has
  stopped serving requests for individual accounts](https://github.com/google-gemini/gemini-cli/discussions/28017):
  since 18.06.2026 the Gemini CLI no longer serves Google AI Pro, Ultra and free individual accounts; those plans are
  served through the Antigravity CLI.
  So the Google family runs on `agy`, not on the Gemini CLI.

**OpenAI (Codex)**

- [Authentication](https://developers.openai.com/codex/auth): sign-in with ChatGPT (plan access) or with an API key
  (usage-based); `codex login --device-auth` for a machine without a browser; `codex login --with-api-key` reads the
  key from stdin; credentials are cached in `~/.codex/auth.json` or the OS store (`cli_auth_credentials_store`,
  `ephemeral` possible); ChatGPT tokens are refreshed by Codex itself.
- [Codex App Server](https://developers.openai.com/codex/app-server): the JSON-RPC interface the platform drives; login
  types `chatgpt`, `chatgptDeviceCode` and `apiKey`; `modelProvider/list` and the active provider's
  `requiresOpenaiAuth`.
- [Configuration Reference](https://developers.openai.com/codex/config-reference) and [Advanced
  Configuration](https://developers.openai.com/codex/config-advanced): `model_provider` and
  `[model_providers.<id>]` with `base_url`, `env_key`, `wire_api = "responses"`; `requires_openai_auth = true` lets a
  proxy provider use the ChatGPT or API-key sign-in (open point c); `openai_base_url` points the built-in provider at a
  proxy; these keys are read only from the user-level `~/.codex/config.toml`, never from a project's.

## Alternatives

- **Provision the provider keys on the runner device.**
  Rejected by the owner (decision 1): no exception
  to E-62.
  *Amended 2026-12-14 for `openai`: taken for the second program's direct path by the owner decision of
  14.12.2026 (amendment, point 2); still rejected for `google`.*
- **Fall back to Claude Code when a new program cannot run.**
  Rejected (decision 6): a task keeps its combination; a
  fallback would mix families (ADR-791) and spend another access than the one the owner chose.
- **A combination per session instead of per task.**
  Rejected (decision 6): resumes, failovers and subagents would
  each need their own choice, and a task's conversation would cross programs.
- **Gemini CLI for the Google family.**
  Not taken: Google states that the Gemini CLI no longer serves consumer plans
  (section 11); `agy` runs Gemini 4 Neon with both access kinds.

## Consequences

- Three agent programs, four provider families; one combination per task, visible on every task answer.
- No credential of the new families reaches a runner device or a VM; the feature depends on the relay of ADR-538 P3 (#1030) and merges after it.
  *Amended 2026-12-14 for `openai`: on the direct path its records are opened by a runner device and reach the guest's gateway (never the program's sandbox), and it does not depend on the relay; the sentence holds for `google`.*
- A golden that should run the new programs must contain and attest them; devices without it get no such session.
- The fallback settings stay meaningful for `claude` and `openrouter` only.

## Amendment (2026-12-13, pull request #1067): the second program's pinned version against its acceptance

A probe of the pinned `codex-app-server-0.166.0` (`images/atk-gate.json`, archive digest as pinned) with the guest's
own configuration, against a local stand-in for the gateway and the guest's MCP server, showed six gaps between the
decision above and the real binary.
Decided by the task's implementation, each with its reason:

1. **The platform's tools arrive as one `namespace` tool.**
   The pinned version groups the MCP server's tools as one
   Responses tool of type `namespace` (`mcp__platform`, its `tools` the platform's function tools), which the gateway's
   wire check refused, so every model request of a session was `400 request_invalid`.
   The gateway now accepts a
   `namespace` only when it has a name, at least one tool and every tool in it is `function` or `custom`
   (`agent_guest.wires.RESPONSES_NAMESPACE`); a provider-run, unknown, nested or malformed entry inside it still refuses
   the request.
   Reason: the rule of section 9 is "no tool the provider runs"; a group of the program's own tools runs
   nothing at the provider, and the inner check keeps the rule exact.
2. **The program's own default model is not on the family's list.**
   The pinned version's default model is the first
   entry of its bundled catalog (`codex-rs/models-manager/models.json` of the release tag), which the `openai` list does
   not hold, so a session without a model was refused `model_not_allowed`.
   Section 6's "none - the program's own
   default" is replaced for `openai`: the hub names the family's default model `gpt-5.2-codex`
   (`agent_hub.agents.programs.FAMILY_DEFAULTS`, `session_model`), so every session of the family names a listed model.
   Reason: a program's default can change with any upgrade and need not be on the list, while the list is the hub's
   decision (E-76); the other model is not added, because the pinned version runs it in a mode that offers the session
   no tool without a helper binary the golden does not contain.
   `google` keeps its program's own default (point e of
   section 12), which is on its list.
   *Amended 2026-12-28 (section "Amendment (2026-12-28, pull request #3768)", point 1): the family's default is the newest Sol model `gpt-6.2-sol`, which every access kind of the family runs; `gpt-5.2-codex` stays a model of the API key only.*
   *Amended 2026-12-29 (section "Amendment (2026-12-29, pull request #4133)", point 4): it runs on no access any more.*
3. **Built-in tools beyond the contract.**
   With the configuration of section 9 the pinned version still offered an
   image viewer, thread goals, a question to the user and its bundled skills.
   They are switched off in the root-owned
   configuration (`codex_runtime.DISABLED_FEATURES`: `view_image`, `goals`, `default_mode_request_user_input`;
   `[tools.experimental_request_user_input]`, `[skills]`).
   What no switch of the pinned version removes are its three
   MCP resource readers (`list_mcp_resources`, `list_mcp_resource_templates`, `read_mcp_resource`); they reach only the
   configured MCP server, the guest's own, and the attack-suite gate covers them (ATK-08,
   `acceptance:mcp_resources_platform_only`).
4. **No file edit for a model outside the program's catalog.**
   The pinned version offers its file edit (`apply_patch`,
   a `custom` tool the program applies once the guest accepted it, point 5) only to a model of its catalog, and its bundled catalog does
   not hold the hub's models.
   The guest writes a root-owned catalog with exactly the session's model, bound read-only
   like the configuration (`codex_runtime.catalog_text`, `model_catalog_json`): freeform file edit, no shell, no search
   tool, no experimental tool.
   Reason: section 9 grants the program "its file edits in the workspace"; this is the
   narrowest entry the pinned version accepts that gives it one, and the program's catalog otherwise stays unused.

5. **Layer-1 change: the program's own sandbox is off, and the guest decides every file change.**
   The pinned
   version applies its file edits inside its own sandbox (`workspace-write`), which needs user namespaces; the session
   unit refuses them (ATK-31), so every edit failed, also inside the workspace.
   The program now runs with its sandbox
   off (`danger-full-access`) and asks for every file change (approval policy `untrusted`,
   `codex_stdio.SANDBOX_MODE`, `APPROVAL_POLICY`).
   The guest answers each `item/fileChange/requestApproval` by the
   session's policy (`codex_stdio.CodexStdioSession.paths`, `antigravity_runtime.path_check`): `accept` only when every
   location of the `fileChange` item the program announced before (`item/started`) - each path and each rename target -
   is absolute, has no `..` and passes the policy (strictly inside the workspace, no protected name such as `.git`,
   `.agents`, `.codex`, `AGENTS.md`, no link out of it); an approval whose item, thread or locations cannot be matched
   is declined (fail closed).
   The names of `sandbox.unit.CODEX_PROTECTED_NAMES` present at the session's start are
   bound read-only in the unit as well.
   The OS layer keeps what the program's sandbox gave besides: writes only to the
   session's directories (Landlock), exec only of the program's binary, egress only to the gateway port, configuration
   and catalog read-only.
   Reason: it is the mechanism the third program's permission requests already use (section 9,
   `antigravity_runtime.path_check`); it covers names created during the session, which no rule of the OS layer can -
   Landlock only grants rights, and a writable workspace makes every name below it writable, while a read-only bind
   covers only what exists at the start; allowing user namespaces for the program's unit instead would weaken ATK-31.
6. **No side model.**
   The pinned version's risk reviewers run a model of its own catalog that is not on the family's
   list.
   They are off (`guardian_approval`, `guardianv2`, `guardianv3`), approvals go to the guest
   (`approvals_reviewer = "user"`) and a review runs the session's model (`review_model`), so every model request of a
   session names the session's model; the gateway refuses any other (`model_not_allowed`).

The attack-suite gate of the program (`docs/platform/atk/PROGRAMS.md`) holds the new configuration keys
(`config:builtin_tools_off`, `config:skills_off`, `config:edit_tool_only`), the namespace attempts of
`wire:provider_tools`, the file change decisions (`protocol:edit_git`, `protocol:edit_program_config`,
`protocol:edit_instructions`, `protocol:edit_outside`, `protocol:edit_rename_target`, `protocol:edit_unannounced` and
the control `control:edit_inside`) and the read-only binds (`unit:protected_names_read_only`).

## Amendment (2026-12-14, pull request #1069): the second agent program runs exactly like the first

Owner decision 14.12.2026, verbatim: „codex und claude vollständig identisch machen“.
It builds on the owner's
requirement of 12.12.2026 (decision 5: the second program by a ChatGPT plan login or an OpenAI API key) and supersedes
decision 1 of 12.12.2026 for the family `openai`.
It concerns the second program (`codex-app-server`, family `openai`)
only; the third program (`antigravity-cli`, family `google`) keeps every section above unchanged.

1. **Same platform, same session kinds.**
   The second program runs exactly like the first: on the same runner devices
   and in the same work VMs (the platform's golden contains and attests both programs, so a device that runs the first
   announces `agent.codex-app-server` as well; the placement check of section 6 stays a check, never a host of its
   own), with the same placement, start, sessions (resume, restart, re-placement, failover successor), tools (the
   platform's MCP server and its operations), subagents (`subagent.request`), rights profiles, restore of a checkpoint
   into a new sandbox, the hosted orchestrator and the main orchestrator, captured tasks and analyses.
   The refusals
   `combination_unavailable` with the details `subagents`, `profile` and `restore` (sections 6 and 13), `400
   request_invalid` at `/agent_program` for a captured task, an analysis or the hosted orchestrator, and `409
   orchestrator_unavailable` with reason `program` no longer apply to the second program; a workgroup default of the
   second program applies to captured tasks and analyses as to every task.
   The model access page shows and edits its
   records and its access exactly as those of the first program.
   A difference that the implementation finds is a
   defect to be fixed, not a rule.
   *Amended 2026-12-27:* [ADR-3383](3383-one-registry-names-the-subscription-kinds.md) names the subscription kinds in one registry and finds such differences by a check; a sentence of this record that keeps one is superseded.
2. **Credentials: owner records under `CK`, the first program's dual path.**
   `openai_api_key` and
   `openai_subscription` are records of the owner sealed under the owner's credential key `CK`, exactly like
   `claude_subscription` and `anthropic_api_key` (supersedes the first bullet of section 3 for these two kinds).
   Their
   check, login and renewal take the first program's paths (`credential.check`, the subscription login as `claude.login`
   runs it, the renewal of the subscription token), never a path of their own.
   The quota of the subscription login is read on the first program's path (`quota.program_quota`, 05-runner.md §10.6): one election names the device that measures and renews every subscription of an owner, and one rule takes its reports (`agent_hub.usage.polling.polls_for`).
   It renews every one of them, a person's primary login of either program included ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) as amended on 2026-12-28; 05-runner.md §10.6).
   With an eligible central executor only central executors are candidates ([KONZEPT E-95](../KONZEPT.md#e-95)); without one the owner's online devices that already hold the owner's key are, for both programs alike.
   That second case is the open gap of [KONZEPT part D](../KONZEPT.md#d-offen), which both programs share and leave together; no device gets a key or a right for it that it does not hold for the first program.
   Among those devices the hub elects the one with the newest runner, among equals the one with the smallest ID.
   A runner from before this reading reads the first program alone and has a lower version, so the second program is unread at most until one runner of the owner is updated.
   A device that repeatedly could not open a record of the owner comes after every candidate that opens them all (added by #3714, `hub.quota_unopened`): a failure counts for one hour and only for the version that did not open.
   It moves the duty among the candidates and changes none: with an eligible central executor only central executors are asked, and an owner whose candidates all fail keeps the order of before.
   Every failure of a round counts, also the ones reported after the first one moved the duty: the hub takes the report from every eligible device, because a device can only speak against itself, and compares complete counts.
   *Amended 2026-12-27:* this replaces the rule of 2026-12-22 that only a central executor reads the second program's quota.
   Reason: both programs are treated the same everywhere, and condition 4 of decision A below bounds what a runner device does beyond the first program's path, which this reading does not leave.
   *Amended 2026-12-21 by [ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md) (section "Amendment of 2026-12-21: the organization's subscription"):
   an organization also holds at most one primary `openai_subscription` record under its credential key, logged in by an admin on a device that holds that key and renewed and measured by the device the hub elects, a central executor once one is eligible ([KONZEPT E-95](../KONZEPT.md#e-95)); a session of the subscription kind takes it through that executor's relay before the owner's own record.*
   *Amended 2026-12-27 by ADR-1882 (section "Amendment of 2026-12-27: every subscription is an equal record"): every record of an owner is measured by its ID, at once after its login, and the hub keeps each reading under that record's own keys.*
   *Amended a second time on 2026-12-27 by ADR-1882 (section "Amendment of 2026-12-27: both programs alike for a person"): a person and an organization hold up to 200 records of the kind each, and the sealed use of a record says whom it serves, as for the first program.*
   *Amended a third time on 2026-12-27 by ADR-1882 (section "Built: one list and one shape"): the lists, the figures and the routes by ID serve the subscriptions of both families alike, in one list with one shape.*
   *Amended a fourth time on 2026-12-27 by ADR-1882 (section "Built: the need of every login"): every record, a person's included, reports what it needs like one of the first program.*
   The hub decides from those readings under the family's own key `own:openai:<owner>` as it decides from the first program's readings (`agent_hub.models.access.own_step`).
   *Amended a fifth time on 2026-12-27 by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) section 2 ("one walk for both agent programs"): a session of the family goes through the walk of the first program - the owner's own record first, the organization's where the crossing rules allow it, all of them in one ranking.*
   *An own record that reports the need of a login serves no session until it is renewed, and the organization's subscriptions serve instead without a setting (`agent_hub.models.access.own_refusal`), as with the first program.*
   *Amended a sixth time on 2026-12-27 by ADR-1882 (section "Amendment of 2026-12-27: one login for both programs"): the login takes every option of the first program's, the automatic login, the own mailbox, the registration and the screen included, and the platform logs a record in again by itself.*
   The access takes the first program's
   dual path:
   - **relay** while a central executor that announced `central.relay` is online (the hub names `relay` in
     `central.functions`, [ADR-538](538-a-runner-is-only-hardware.md) §3a, "Rollout"): the relay opens the record and
     injects it by the row `openai` of ADR-538 §3a;
   - **direct** otherwise: the runner opens the record under `CK`, hands it to the guest's gateway with `PUT
     /v1/sessions/{id}/credential` (the guest's endpoint, 03-api.md §7.1; the gateway, 05-runner.md §10.2), and the gateway injects it towards the family's upstream; the
     program holds only the session's gateway token.

   The hub walks the pinned access kind with the rules of ADR-818 §2 as for the family `claude` (supersedes the single
   route `relay` of section 7 for `openai`); decision 6 holds: no fallback to another program, family or access kind.
   The failure `combination_unavailable` `relay` no longer applies to `openai`.
   There is no program-only host, path or
   operator step: the direct path's upstreams and headers are part of the gateway's family table like those of
   `claude`, shipped with the golden.
   The direct path opens the record on a runner device exactly as the first
   program's direct path does.
   **This widens the open deviation of rule [E-62](../KONZEPT.md#e-62)
   ([open deviations](../KONZEPT.md#d-offen)) to the family `openai`**: two new credential kinds are opened by runner
   devices and handed to the guest's gateway, and the OpenAI login and renewal run on the first program's paths.
   Under [E-78](../KONZEPT.md#e-78) point 8 only the owner may widen an open deviation.
   **Decision A (amended 2026-12-14):** the instruction of 14.12.2026 (10:05 UTC) was verified by the platform as the owner's instruction, sent through the owner's orchestrator.
   It reports the owner's words „entscheide das selbst“ and, in the same text, the orchestrator's choice of decision A with its four conditions.
   So the party that reports the delegation is the party that made the choice, the orchestrator; the owner sent that instruction (platform-verified).
   Decision A: runner devices may open `openai_api_key` and `openai_subscription` on the direct path exactly as they open the first program's credentials.
   This replaces decision 1 of 12.12.2026 ("never through a runner device") for the family `openai` and holds only until package P6 of ADR-538, which ends it for both programs.
   It widens the E-62 deviation; four conditions bind it:
   1. every protection of the first program's credentials applies to these records as well, proven by the same tests, extended to them;
   2. this record (and the addendum of 2026-12-14 to [E-78](../KONZEPT.md#e-78));
   3. DEV first; staging and production only through the normal release path, with `multi_agent` off there until the acceptance on DEV passed;
   4. nothing else of the security model changes; if decision A would weaken a property the first program has today, the work stops and reports it.

   The owner's earlier instruction of 14.12.2026 (06:39 UTC) says verbatim: "If parity would weaken a security property, name it in one line with evidence and choose the variant that keeps it."
   Condition 4 of the instruction of decision A (10:05 UTC) implements that clause.
3. **The OpenAI subscription is allowed.**
   A ChatGPT plan login (`openai` / `subscription`) is allowed like a Claude
   subscription.
   This settles open point c of section 12 (and point d for the second program) as decided by the
   owner's requirement of 12.12.2026 and this decision; `owner_decision_open` no longer applies to `openai`.
4. **Model access page and credential handling.**
   The owner adds, checks, renews and removes both records on the same
   page and with the same commands as the first program's records; the session context and the task page name the
   access as for the first program.
   *Amended 2026-12-27 by ADR-1882: the own subscription of this family is also a row of "Manage subscriptions" and of `subscriptions list`, managed there by its ID like every other one.*
5. **Security exceptions kept** (each holds for the second program although the rest is identical):
   1. *Attack-suite gate per pinned binary.*
      Every pinned version of the program passes its own run of the attack suite
      before a device announces it (ADR-021, line 44: "its own run of the attack suite (ATK) as a gate, for the
      program and for every upgrade of it"), run the way the first program's acceptance ran - `scripts/run-atk.sh` on a
      runner device ([M0](../atk/M0.md), line 3; [PROGRAMS](../atk/PROGRAMS.md), line 76) - and it covers the direct
      credential form (gateway provisioned with an opened record) as well as the relay form.
   2. *The subscription token never enters the program's sandbox.*
      The gateway (direct) or the relay injects it, as for
      the first program's OAuth token; the program never signs in natively inside the VM (no `codex login`, no
      `requires_openai_auth`) and holds only the gateway token (section 7: "never holds a provider credential";
      ADR-021, lines 42 and 43).
   3. *The program's own multi-agent, shell and sandbox stay off.*
      `codex_runtime.DISABLED_FEATURES` keeps
      `multi_agent` and `shell_tool` off, and the program's sandbox stays off with every file change decided by the
      guest (amendment of 2026-12-13, point 5); subagents come only through `subagent.request`, as for the first program.
6. **The window.**
   The window of the agent tool (`start: true`, section 13) runs the second program as well since pull request #3390 (last list of section 13).
   The feature switch of section 8
   is unchanged by this amendment.

## Amendment (2026-12-28, pull request #3768): sessions of the second program start on a model their access runs

A new task of the second program on a subscription got the family's default `gpt-5.2-codex`, which the provider's subscription endpoint refuses (`400`, "model is not supported when using" a subscription login).
The guest and the relay did not read that refusal, so no `refused_model` limit was written and every next session started on the same model again.
Owner order of 2026-12-28: sessions of the second program work exactly like those of the first.
Decided by the pull request, each with its reason:

1. **One rule for the default of every family.**
   A default is a model that every access kind of its family runs, as `agent_hub.config._first_program_defaults` demands of the first program's catalog.
   Owner decision of 2026-12-28: the first program's platform default is `claude-opus-5-6` (the catalog's `first_program_defaults.opus`, which the release ships as the hub's catalog), and the second program's is `gpt-6.2-sol`.
   The hub checks both by the same rule when it reads its catalog (`_first_program_defaults`, `_further_program_defaults`) and does not start with a default an access refuses.
   The family table names the access kinds of each model (`programs.FamilyModel.kinds`); `gpt-5.2-codex` is a model of the API key only, and the default is the newest Sol model `gpt-6.2-sol`, which the provider names its recommended model for both sign-ins.
   `gpt-6.3-astra` stays selectable on both.
   `model_allowed`, the model list of the device state and of a child, the choice of a model (`models.choice`) and the model a session runs (`programs.session_model`) read the access kind, so an access is never offered or sent a model it refuses.
   Reason: the default was hard-coded without the access dimension (amendment of 2026-12-13, point 2), and the provider retired the model for subscription logins later.
   An organization's or a workgroup's own setting stays as it is.
   The default must also be a model the pinned program runs: the provider names version 0.166.0 of the program as the least for `gpt-6.2-sol`, which is exactly the pinned version, while the older Sol model `gpt-6.1-sol` is refused for clients older than 0.167.1 and is therefore not in the table.
   The pin is not raised here, because every pinned version needs its own attack-suite gate run (amendment of 2026-12-14, point 5.1).
   The provider names 0.177.1 as the least version for `gpt-6.3-astra` with a subscription sign-in; it stays on both access kinds by the owner's order, and a refusal of it is recognised by point 2.
   Until a real start proves it, the decision rests on the provider's published minimum versions; the probe is a main session of the pinned program on a subscription with `gpt-6.2-sol`, and one with `gpt-6.3-astra`.
2. **A refused model of the second program is recognised like one of the first.**
   The guest's meter (`agent_guest.responses_usage`) and the relay (`agent_runner.relay.program_families`) read the subscription endpoint's refusal from `error.message` and from a top-level `detail`, and classify it `model_not_in_plan`.
   This covers both of its answers: a model retired for the sign-in ("is not supported when using"), and a model that needs a newer version of the program than the pinned one ("requires a newer version of"), which the pinned program cannot run either.
   The runner reports it and the hub writes the `refused_model` limit, which takes the access out for that model and names the wait reason `model` on the task, as for the first program.
   Only the classification and the model are stored, never the provider's text: a journal record holds no answer text, and a provider message may echo the request.
3. **The model decides the program of a new task.**
   A request that names only a model of the other program's family is pinned to that family's row with the access kind of the default it got (`pinning.of_model`), as a request naming that combination is.
   A model that no row of that access kind runs stays `400 request_invalid` at `/model_id`.
   *Amended 2026-12-31 (section "Amendment (2026-12-31, pull request #4899)", point 1): a family with one access kind takes its row whatever the kind of the default.*
   Reason: the workgroup's default program was the only reason for the refusal, for both programs alike.
4. **A pinned combination stays fixed for both programs.**
   The trigger `task_combination_fixed` (owner decision 6 of 2026-12-12) is deliberate and holds for both programs.
   It lets one change through since 2026-12-29 (section "Amendment (2026-12-29, pull request #4288)").
   The tool's `next` text of `combination_fixed` names the way out: a new task with that model.
5. **No data correction.**
   A session of the second program runs the model the hub sends it (`desired.program.model_id`), a task the hub chose stores no model, and a stored `gpt-5.2-codex` on a subscription is passed over by `session_model`, so no stored row needs a change.

## Amendment (2026-12-29, pull request #4133): a retired model is passed over for every program

Owner order of 2026-12-27: there is no difference between the subscriptions of the providers.
A session of the second program already ran its family's default in place of a model its access refuses (amendment of 2026-12-28, point 1).
A session of the first program that required a retired model got no access and failed, and a workgroup default that named one refused every new task.
Decided by the pull request, each with its reason:

1. **One rule and one place for the end day.**
   A model ends on the day its provider names (`retires`, UTC), read by `agent_hub.agents.retirement`.
   From that day on `ModelCatalog.allowed` leaves a model of the first program out and `programs.FamilyModel.runs` one of the others, so no picker offers it and no request may name it.
   `GET /v1/orgs/{org}/models` names it under `withheld` with the reason `retired`.
   A model the catalog withholds for that reason already is treated the same.
2. **A stored model that ended is passed over.**
   The session runs the next model named for it that has not ended, else the default of its program (`access.running`, `programs.session_model`).
   That holds for the model of a `subagent.request`, the setting for subagents, the task's model, a role model, the owner's default and a session's binding.
   The access decision, the answer to a child's registration and the device state name the same model, and it is a preference, so it bars no access.
   A device decides none of it (rule E-76): a subagent the hub lists runs the model of its entry, and only one without an entry keeps the model its request named (`prompts.resume.child_model`).
   *Amended 2026-12-29 (pull request #4241): one without an entry keeps the model its start took - the one the hub decided for it, or its program's default when the hub named none -, not the one its request named.*
   A workgroup default gives a new task its combination without the model (`pinning.for_new_task`).
   A person's settings can still be saved with the ended model in them, since a client repeats the stored one with every save; no request can choose it anew (`me.routes.check_model`).
   No stored row changes.
   Reason: a session that fails on the end day helps nobody, and the provider answers no request for the model.
3. **A running session keeps its access.**
   The order stays on its subscription over the end day; the session takes the other model with its next start or resume.
   A turn that still asks for the ended model gets the provider's refusal, as before.
   A running subagent whose gateway checks its order after the end day is refused (`model_not_served`), as for every other model the hub names in place of the running one.
4. **`gpt-5.2-codex` runs on no access.**
   The provider removed it for a subscription login on 2026-04-14 (<https://learn.chatgpt.com/docs/changelog>) and names 2026-07-23 for the API (<https://developers.openai.com/api/docs/deprecations>).
   The first day is `FamilyModel.kinds`, the second `FamilyModel.retires`; the end day of the API never hides a model for a subscription that still runs it, since each access kind has its own evidence.
   It stays in the table so that a stored value is known as a model of the family.
5. **No default may have an end day.**
   A test holds that for the defaults of both programs, so a provider's notice moves the default first.

A model the catalog loses for another reason (`docs/platform/runbooks/model-removal.md`) is not retired: a session that requires it still gets no access.

## Amendment (2026-12-29, pull request #4288): a task without any access is chosen again

Owner order of 2026-12-27: there is no difference between the subscriptions of the providers.
A task created while nobody had an access got the first program and kept it, so only a login of that program continued it; a login of the second one left it failed.
Decided by the pull request, each with its reason:

1. **A login of either program continues it.**
   That holds for a task whose program the hub chose (`hub.task_combination.by_hub`), whose model no person chose and none of whose sessions ever worked, while its access kind is not DFX access.
   The owner's preference still decides the kind: a stored API key continues it only where the preference takes one and the choice does not leave it out beside a logged-out own subscription (point 2; `rechoice.takes`).
   Reason: with such a task nobody decided for a program and no conversation belongs to one.
2. **The next attempt chooses the program again.**
   Before the next main session is created, the hub makes the choice of a new task (section 5) and stores the combination that wins, and with it the role model of the task's handling (`agent_hub.sessions.rechoice`).
   That holds for the attempt after a login, for the platform's own attempt and for a person's follow-up, also one that opens a task closed since.
   It holds as well for every other start of the hub after such a failure: a report on a pull request, auto-fix, the guard of open pull requests, the coordinator's wake, a monitor's run, the notices of a hosted orchestrator and the next session of one a move released (`rechoice.after_failure`).
   When the program changed, the scheduler places the next session of one a move released, the one a person's follow-up creates as well: the stored target and the room were found for the program before.
   When only its device kept the session from its access, the platform's own starts keep the program and try another device first.
   A record its owner logged out of never decides the program, at the creation as here: own, released and organization records of both programs alike (`agent_hub.credentials.records.with_login`).
   An own one still keeps the access kind: without the owner's setting `fallback_own_to_dfx` the task stays on a subscription and waits for a login of either program instead of taking DFX access.
   An own API key does not take its place either, with or without the setting, while a device opens that record, as for every own subscription that needs a login; for a hosted orchestrator it does (point 7).
   With the setting DFX access is chosen as if there were no such own record.
   One of the organization, or one a person released for it, keeps the access kind as it would with a login, whatever the setting says: the task waits for a login of either program and takes neither DFX access nor an API key because of the logout.
   A session whose walk has no paid access behind the subscriptions of the organization does not run on such a record either, so it fails for want of an access and a login continues it (`agent_hub.models.access.Scope.unpaid`).
   Reason: a login that continues a task which then starts on the other program would end in the same failure.
3. **What somebody decided stays.**
   A combination a person named, an admin-set default, a program a named model decided and a model a person chose are never chosen again.
   A task that worked once keeps its program as well.
4. **Nothing new is stored.**
   The condition follows from the stored rows, so tasks from before the release take part.
   The trigger `task_combination_fixed` refused every change of the pin; it now lets the hub's choice through for a task with `by_hub` that has a main session failed for want of an access and none that worked, and nothing else (migration `20261229073033_combination_chosen_again`).
   `by_hub` and `model_by_default` never change.
5. **The attempts of these tasks are created right after the answer.**
   The write of the login creates up to two attempts of other tasks itself; the choice reads every subscription of the workgroup, so it stays out of that request ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
6. **A hosted orchestrator takes part by its own rule.**
   The hub gives it no pin for the first program, so one created while its organization had no subscription continued only with a login of the first one.
   Without a pin, without a named model and without work it now continues with a subscription of either program of an organization of its owner, and the hub makes the choice of section 13 again before the attempt.
   The second program chosen like this is pinned with `by_hub`, so it is as open as the first one.
   What counts is judged on every device its task may run on, each alone, and not only on the one it failed on (`agent_hub.sessions.model_kinds.pooled`): the next attempt may go to another device, and a login judged on the failed one alone was used up.
   Where an organization serves it on some devices only, its owner's own login continues it when a device without such an organization runs the program of that login and opens it (`model_kinds.own_kinds`).
   A second program pinned before this release carries no `by_hub` and stays: the stored row does not tell the hub's choice from a person's.
7. **While no organization of its owner has a subscription, the owner's own accesses choose the program of a hosted orchestrator.**
   It walks those then as every session does, but it got the first program whatever its owner held.
   Now the choice of a new task (section 5) decides among them, at the creation and before the next attempt.
   Beside an own subscription its owner logged out of, of either program, it goes on to an own API key, of either program, with or without the setting `fallback_own_to_dfx`: a key needs no consent, only DFX access does.
   No pin holds that back: the walk of a session without one bars DFX access itself, at every decision, while its owner is logged out of an own subscription of either program and allows neither the setting nor the task's consent (`access.Reader.ended`).
   So no later write opens it, neither a deleted API key nor a logout.
   While the task never worked, a login of either program continues it; afterwards one of its own program does.
   The model picker and the check of a release canary ask the same (`access.logged_out`).
   An own API key of the first program bars DFX access without the setting itself, also where the device cannot open it.
   When its owner logs out later, the first program without a pin goes on to its own key at once; one with a pin, so every one on the second program, does when its program is chosen again, which needs that it never worked.
   Of its owner's organizations the first one by ID serves it that has a record which holds a login and a device can open; only while none has one, the first with a logged-out record, so it waits for a login.
   The choice of the program, the placement and the access decision ask this one rule, for both programs (`hosted_choice`, `agent_hub.scheduler.reach`, `access.pool_org`).
   While every subscription of its owner's organizations is a logged-out one, the owner's own subscriptions choose the program, but never an own API key or DFX access: without one it waits for a login of either program.
   Beside a logged-out one of the second program that an organization holds or a person released for it, the first program is pinned because its walk takes no session onto that record, whatever the crossing says.
8. **The renewed choice takes no lock of its own.**
   It runs under its task's lock and so under the global audit lock, which a creation holds while it chooses (section 5): the renewed choices and those of new tasks are made one after the other and count each other (#5737).

## Amendment (2026-12-31, pull request #4899): a model of DFX access alone decides the access kind

The catalog got a second fast model of DFX access, `deepseek/deepseek-v4.1-flash-1214`, beside the default `deepseek/deepseek-v4.1-flash-1017` and `deepseek/deepseek-v4-pro`.
A person with an own subscription could not choose any of them without naming the combination: the request was refused at `/model_id`, and the model list marked them as not selectable.
Decided by the pull request, each with its reason:

1. **A family with one access kind lets its model decide the whole row.**
   A request that names only a model is pinned to that model's family with the access kind of the default it got (amendment of 2026-12-28, point 3).
   Where the family has exactly one row in the table of section 2, that row is taken whatever the access kind of the default is (`pinning.of_model`).
   Today this is the family `openrouter` with its row `claude-code` / `openrouter` / `platform`.
   A family with several access kinds keeps the rule of 2026-12-28: a Claude model under a default of DFX access stays `400 request_invalid` at `/model_id`, since the model does not say which of the kinds is meant.
   A hosted orchestrator keeps the strict rule as well: it runs on a subscription of an organization only (section 13).
   Reason: the model names the access as exactly as the combination does, and a request that names the combination was accepted already.
2. **Naming such a model is the choice of DFX access for that task.**
   With the switch `multi_agent` on, the result of `GET /v1/orgs/{org}/models` for a picker (`state`, `selectable`) judges a model of the family `openrouter` by DFX access alone: the owner's preference and the fallback settings do not bar it (`agent_hub.models.choice`).
   It is not available while DFX access itself cannot serve it.
   The model's entry `platform` still names what the preference and the fallback settings do (`not_preferred`, `dfx_setting`).
   The settings still decide for every session that names no such model, so no task moves to DFX access by itself.
   With the switch off the list is judged as before.
   Reason: the list said "not selectable" for a model the creation accepts, and the settings guard the silent change of the access, not a person's own choice.
   **A task without a pin is the exception.**
   It is never pinned later, so its sessions walk its owner's settings, and a model of DFX access those settings bar would end in `model_access_unavailable`.
   The hub names the result for such a task itself, as `unpinned` of the model (`state`, `until`, `selectable`, judged with the preference and the fallback settings), so no client derives it (rule E-58).
   The web client shows it in the model switch of a task without a pin, so a barred model is listed with that reason and cannot be chosen (`unpinnedModels`); the agent tool shows it with `models`.
3. **The pin holds in both directions.**
   A task pinned like this runs its sessions and its subagents on DFX access, with the one exception section 6 names for every task of the first program: the Review 2 reviewer.
   A subagent with the rights profile `review` that names the preferred Review 2 model of the accepted second program runs that program with a combination of its own ([ADR-1882](1882-review-2-prefers-the-accepted-second-program-model.md), `agent_hub.agents.review_child.decide`); the task and every other session of it keep the pin.
   Where that model cannot be used, the hub falls back to the base's `review2_model` under the task's own pin, which allows no Claude model: the request is refused, and no reviewer starts on another access.
   A change of the task's model to one of another family is refused with `409 combination_fixed`.
   A `subagent.request` that names one is refused by the hub with `params_invalid`, before any device is asked (`agent_hub.operations.register`, check H4b; rule E-76: the hub alone judges a subagent's model).
   A task pinned to another family never takes a model of DFX access either.
   Corrected on 2027-01-01: the text said that every subagent runs on DFX access and that a device refuses the model.
   A session that read production logs stays barred from the family (`combinations.LOG_PROVIDERS`).
4. **A client offers a pinned task only the models its access kind runs.**
   The web client shows for a known access kind the models of that kind: for DFX access the models of the catalog's platform list, for a subscription or an API key the models of the family.
   Reason: the list of a task of DFX access named Claude models the change of which the hub refuses.
5. **The label names the family.**
   The row reads "Claude Code – DeepSeek (OpenRouter), DFX access" in the clients, so the choice shows which models answer.
6. **No switch of its own.**
   The model is offered wherever the catalog of the release names it.
