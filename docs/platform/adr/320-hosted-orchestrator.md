# ADR-320: The hosted orchestrator – one menu entry, set up in the background, kept across a pause and a VM switch; it only captures tasks and manages other sessions

Status: Accepted (2026-11-30; §3 by the owner's decision of 2026-12-01; §1 model access and §1a by the owner's
decision of 2026-12-04, see "Change of 2026-12-04"; its chat is also mirrored to the user's linked Telegram
chats since ADR-706, see §3, pending the owner's E-57 decision). §1 ("exactly one" and the replacement of another orchestrator)
superseded by [ADR-432](432-any-number-of-orchestrators.md) (2026-12-02); "exactly one per user" of the hosted
orchestrator itself restored by [ADR-763](763-one-hosted-orchestrator-per-user.md) (2026-12-07, decision of the owner).
The limit of §3 to capturing tasks and managing other sessions (the tool's allow-list, the hub's writes and the runner's copy) is replaced by [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17, the owner's decision): on agent.dfx.swiss the hosted orchestrator may do everything its user may, but the person's passkey, account-security and approval steps.
§3 amended by [ADR-908](908-telegram-pictures-and-files-as-attachments.md) (2026-12-10, the owner's decision of D-835-2):
the hosted orchestrator's agent may upload and commit prompt attachments, to attach the files its user sends it to the
tasks it creates or prompts (`--attach`); `--file` stays refused in a session.
§3 and the "Change of 2026-12-04" amended by [ADR-912](912-orchestrator-reads-code-and-web-pages.md) (2026-12-10, the owner's decision): the
orchestrator may look up code and web pages itself, read only (GitHub reads, `github.checkout` with `Read`, `Grep`,
`Glob`, the platform browser's read tools, web search); every write and every browser input stays refused.
§3a point 2 amended by [ADR-989](989-orchestrator-decides-obvious-choices-itself.md) (2026-12-11, the owner's directive):
obvious and professional choices are decided, recorded and reported; only real business decisions are asked.
§3 amended by [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) (2026-12-26): the hosted orchestrator has the same mission as the user's local orchestrator and the coordinating GitHub writes it needs; it still writes no code, documentation or review.
§1 amended by pull request #3390: the hosted orchestrator runs on either agent program, on the subscriptions of an organization of its owner.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §4 - from P4 the orchestrator's state is sealed between the guest and the central executor and the runner carries only ciphertext; a runner device of the platform no longer seals or opens it under `CK` (§2); devices of an organization keep this decision until D-538-1 (§6).
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): section 2 is superseded where the approval of the hosted orchestrator needs the person's browser, and so are the words above that except passkey, account-security and approval steps.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, A3).

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [E-04](../KONZEPT.md#e-04), [E-11](../KONZEPT.md#e-11)
- Deviates from DESIGN.md: no
- Summary: The hosted orchestrator: the menu entry "Orchestrator" opens the user's one hosted orchestrator (a task with `orchestrator: true` in the private organization, `hub.hosted_orchestrator`), created and approved in the background without a dialog or a further passkey gesture (the owner's decision: the unlocked identity of the signed-in browser is the approval);
  the built-in profile `orchestrator` lets it only capture tasks and manage other sessions (no operation type, no file tools, no web search, only the orchestration routes at hub and runner, never changed); kept across a pause (no revocation at a suspend) and moved with a VM switch (its state sealed under the user's `CK`, kept only on the device)

Builds on [Idee 34](../KONZEPT.md#k-idee-34) ("ein delegierter Hauptorchestrator pro Nutzer … auf DFX-Hardware oder
lokal … nur kontrollierte Plattformoperationen"), [ADR-082](082-agent-own-identity.md) §6 and §9.6–§9.9 (a running main
session of the user's own task in the user's private organization on a platform device becomes the main orchestrator)
and [ADR-094](094-rights-profiles-and-agent-roles.md) (rights profiles).
Deviates from Idee 34 and ADR-082 §6.3/§6.4
in the approval gesture (§2, a decision of the owner) and from ADR-082 §6.6 and §9.9 in the end of the orchestrator at
a pause (§4).
Specification: [11-agent-access.md](../spec/11-agent-access.md) §11a, [05-runner.md](../spec/05-runner.md)
§17.7, [03-api.md](../spec/03-api.md) (`POST /v1/tasks` `orchestrator`, `GET /v1/me/orchestrator`).

## Context
The owner's requirements, verbatim:

- „auf agent.dfx.swiss will ich einen "Orchestrator" Menüpunkt der mich zum Orchestrator Session bringt"
- „ich will einen hostet orchestrator, eine claude session die auf agent läuft, die nur orchestriert und sonst nichts
  anderes. also schon das bestehende konzept aber ich will es hostet nutzen können und ich will es in der Menüleiste
  ganz einfach finden können"
- on the approval: „das muss automatisch im hintergrund passieren"

Until now a user reached the orchestrator on platform hardware only by hand: create a task in the private organization,
wait for its session, open the session page, choose "Make this session my main orchestrator", confirm with a passkey.
The orchestrator ended with every pause of its session (a suspended VM held no keys, ADR-082 §9.9), it could never move
to another VM (it has no context checkpoint, ADR-082 §6.6, so the golden switch held its VM), and nothing kept it from
developing itself.

## Decision

### 1. One menu entry, exactly one hosted orchestrator per user
- The main navigation has the entry **Orchestrator** for every signed-in user: below Home and Tasks, in the bar on a
  phone.
  It opens `/orchestrator`, a lazily loaded page that shows the orchestrator's state as the hub computes it
  (§1a) and then shows the orchestrator's task page there, on its Claude Code view (`?tab=terminal`, ADR-105; since
  2026-12-02 the plain link of a task opens "Details").
  The page belongs to no organization and never changes the selected one (ADR-763 §3a).
- The page runs `core/agents/hosted.ts`: `GET /v1/me/orchestrator` names the user's hosted orchestrator (its task, the
  task's newest main session and that session's orchestrator agent).
  Without one, the browser creates it: a task in
  the default workgroup of the user's private organization (verified log: private, founded by the user, no other active
  user member) with a fixed first prompt and **`orchestrator: true`** in `POST /v1/tasks`.
  Then it waits for the main
  session to run and, unless its agent is active already, approves it (§2).
  A task whose main session ended gets the
  first prompt again, which starts a new main session of the same task.
- **Either agent program** (pull request #3390): `POST /v1/tasks` with `orchestrator: true` takes `agent_program` `claude-code` or `codex-app-server` with the access kind `subscription`; the third program is `400 request_invalid` at `/agent_program`, another access kind at `/access_kind`.
  Without a named combination the program follows ADR-1027 section 13: the workgroup's default, else the named model, else the program with the freer subscription, by one rule for both programs.
  The hosted orchestrator walks the subscriptions of its program in an organization of its owner, never an own access of a private organization and never DFX access, with the same order, limits and states for both programs (`agent_hub.models.access`).
  Its main orchestrator pairing, its profile `orchestrator` and its second MCP server are the same on both programs.
- ~~**Exactly one per user**~~ (any number since ADR-432 §7, see below) at the hub: `hub.hosted_orchestrator` (primary
  key `user_id`, unique `task_id`; since `0088_hosted_orchestrator_tasks` it only names the user's newest one for the
  previous hub code, the rows per task are in `hub.hosted_orchestrator_task`), written in
  the transaction that creates the task.
  A second one is `409 id_conflict` while the first task is not closed; a closed
  one is replaced.
  Outside the user's private organization `409 orchestrator_unavailable` (`not_private`); never
  together with an analysis or as a captured task (`400 request_invalid`).
  The audit row `task.create` carries
  `orchestrator: true`.
- ~~"Exactly one main orchestrator" (Idee 34, ADR-082 §3) holds as before: the hosted orchestrator's agent is a
  session pairing like any other and replaces a local main orchestrator, and a later pairing of either form replaces
  it.~~ **Superseded by [ADR-432](432-any-number-of-orchestrators.md) (2026-12-02):** the hosted orchestrator's agent
  is added next to the person's local orchestrators and other platform orchestrators and replaces none of them; none
  of them replaces it.
  Revocation is unchanged (settings, `agents revoke`, the end of the session); its requests are
  audited as "Agent of <user>".
  "Exactly one per user" of the hosted orchestrator itself (the point above) became a
  list in the second step of ADR-432 (§7, built): `hub.hosted_orchestrator_task` has one row per task (migration
  `0088_hosted_orchestrator_tasks`), a second and every
  further one is created next to the others (no `409 id_conflict`), `GET /v1/me/orchestrator` adds the list
  `orchestrators`, and the page lists them with "New orchestrator", "Open" and "Close" instead of finding or creating
  exactly one; the start described above runs for the one the person chose.
  **Restored by
  [ADR-763](763-one-hosted-orchestrator-per-user.md) (2026-12-07):** exactly one hosted orchestrator per user, always
  the same one: a second one is `409 orchestrator_unavailable` (reason `exists`, whatever the state of the first
  one's task), the page finds or creates the one and opens it, and a closed one is reopened by the next opening.
- Billing is that of every session of the task (KOR-31): the task is an ordinary task of the user.
  **Model access**
  (change of 2026-12-04): the orchestrator runs on the subscriptions of the user's other sessions, never on the
  user's own (private) subscription - its main session takes the platform's pool of an organization of the user
  (`agent_runner.model.hosted`, below).

### 1a. The page tells the truth (change of 2026-12-04)
`GET /v1/me/orchestrator` carries for each hosted orchestrator the **`status`** the hub computes (`agent_hub.agents.hosted.status`): `phase`
(`closed`, `ended`, `stopping`, `waiting` - its device failed and the platform continues it, ADR-087 -, `starting`,
`paused`, `connecting`, `running`), the `step` of a start (the session state), `since` when (the watchdog's
`SINCE_SQL`), the `reason` (the failure reason, the pause reason, the task's waiting reason, or `claim_missing` for
`connecting` while the agent is active and the session's device measured its claim missing in the session's VM - the
hub restores it, so the page waits and pairs nothing anew, §4 -, or `claim_lost` for `connecting` after that restore
could not succeed and the hub revoked the agent, so the page pairs anew; for both `since` is the time of the first
report of the missing claim), `until` (when a
model-quota pause ends by itself), `prompt_waiting` (a prompt already waits undelivered for the session) and
`resumable` (a prompt of the user continues it now: an ended one, a closed one - the prompt reopens its task, ADR-763
§5 (not a prompt with `running_only`, e.g. a Telegram text, ADR-706) -, or a paused one unless only new credit ends the pause
or its quota is still used up - and never while a prompt already waits, so no page, tab or click sends a second one).
A quota pause whose `until` has passed, or that the runner reported ended, is resumable: an idle session paused for
quota stays suspended until its next prompt (`agent_runner.model.fallback`), and the runner delivers that prompt once
the pause ends.
The page and the agent tool (its `api GET /v1/me/orchestrator`) show the status as it is and derive
nothing (task 01a24219: no business computation in the client); every reason the platform reports has words in both
languages.
"Orchestrator wird gestartet" stands only for the phase `starting`.
Opening the orchestrator (the page,
ADR-763) continues it when it is resumable (one follow-up prompt: the resume prompt for a paused one, "kept across a
pause", §4; the first prompt again for an ended one and for a closed one, whose task the prompt reopens, ADR-763 §5); a pause that cannot go on now, one still paused a minute after that prompt and any state that
lasts longer than a start (a long start, a stop, a failover) are shown with their reason, since when and when they
continue; the page follows them live, goes on by itself once the phase changes or a resume becomes possible, and
"Jetzt fortsetzen" stands where a resume is possible.

### 2. The approval runs in the background (decision of the owner)
Owner's decision, verbatim: „das muss automatisch im hintergrund passieren" – meant are the creation and the approval
of the orchestrator.
So:

- There is **no dialog and no further passkey gesture**.
  The approval is the existing passkey sign-in of the browser
  session, i.e. its **unlocked identity**: only that identity signs the delegation certificate, the batches (since
  ADR-432 with `agent_add{alongside: true}`, no replacement) and the handover.
  If the sign-in has expired, the normal sign-in applies (`/orchestrator` needs the
  unlocked identity like every protected route) and the page continues afterwards.
- The hub accepts the confirmation `POST /v1/me/agents` of a pairing of the **main session of the user's own hosted
  orchestrator** from the user's browser session without the pairing-tagged login (`hosted.skip_gesture`).
  For every
  other pairing the gesture stays as it is (ADR-056, ADR-082).
- What stays: only the person's browser session requests, confirms and hands over (an agent – also the user's own –
  and a device get `403 forbidden`, ADR-082 §6.4); only in the user's own private organization and on an active
  platform device (§9.6); the browser checks the private organization in the verified log, the keys' fingerprint and
  the device's signature over it under the device key of the verified platform log (`pairing_mismatch` stops the
  start); the runner checks the user's signature over the handover; exactly one; audit; revocation.
- This deviates from the explicit passkey step of Idee 34 ("mit Passkey bestätigt") and ADR-082 §6.3, §6.4 and the
  threat table of 11-agent-access.md §11 ("the confirmation needs the pairing-tagged passkey login").
  Residual risk,
  stated: a script running in the signed-in, unlocked browser tab could now make the user's hosted session the main
  orchestrator without a gesture.
  Such a script can already sign anything as the user (the identity is unlocked in
  that tab), so the gesture protected nothing the unlocked tab does not already hold; it was a second confirmation of
  intent, which the owner gives up for this one session kind.
  [KONZEPT.md](../KONZEPT.md) stays unchanged.

### 3. It does nothing itself: it captures tasks and manages other sessions (decision of the owner, 2026-12-01)
Owner's decision of 2026-12-01, verbatim: „der Orchestrator darf nichts selbst erledigen. er darf ausschliesslich
tasks erfassen und andere sessions managen. jegliche andere arbeit ist ihm verboten"

**Amended by [ADR-912](912-orchestrator-reads-code-and-web-pages.md) (the owner's decision of 2026-12-10):** the
profile allows the read-only lookups listed there (GitHub reads, `github.checkout` with `Read`, `Grep` and `Glob` in
its own workspace, `browser.open`/`browser.close` with the browser tools that open and read a page, web search).
Where
this section says "no operation type", "no file tool", "no web search" or "the browser", ADR-912 §1 and §2 apply
instead; everything else of this section stays.

It replaces the broader profile of the first draft (GitHub writes, merges and releases through operations) and takes
over the orchestrator mode of task 01a22cb8 (#324: the profile also after a resume, the hook refusing every withheld
tool, no web search).
[KONZEPT.md](../KONZEPT.md) stays unchanged.

**Allowed, and only this** (as built):

- What: capture a task with its title and fields
  - Agent tool command (MCP server `orchestrator`): `task create`, `task capture` (fields, also `--assignee`; `task start` of a captured task)
  - Hub route: `POST /v1/tasks`
- What: instruct a session, answer it, give an approval, resume or restart its session
  - Agent tool command (MCP server `orchestrator`): `task prompt`
  - Hub route: `POST /v1/tasks/{task}/prompts`
- What: withdraw its own waiting prompt
  - Agent tool command (MCP server `orchestrator`): `task queue`
  - Hub route: `POST /v1/tasks/{task}/prompts/{event}/withdraw`
- What: read state and messages
  - Agent tool command (MCP server `orchestrator`): `task show`, `task follow`, `task wait`, `task overview`, `task list`, `task queue`, `session show`; the platform tools `get_context`, `list_tasks`, `get_task`, `get_task_messages`, `get_notifications`
  - Hub route: `GET`
- What: read its user's organizations and their workgroups, to capture a task where it belongs (the amendment of 2026-12-12 below)
  - Agent tool command (MCP server `orchestrator`): `org list`, `wg list --org`
  - Hub route: `GET`
- What: stop or interrupt a session
  - Agent tool command (MCP server `orchestrator`): `session stop`, `session interrupt`
  - Hub route: `POST /v1/sessions/{session}/control`
- What: close a task
  - Agent tool command (MCP server `orchestrator`): `task close`
  - Hub route: `POST /v1/tasks/{task}/close`
- What: the working modes of a task (KOR-75; a field of the tasks it captures, rule [E-49](../KONZEPT.md#e-49): its person switches them in the web)
  - Agent tool command (MCP server `orchestrator`): `modes list`, `task mode on|off`, the connector tool `set_task_mode`
  - Hub route: `GET /v1/modes`, `PUT` and `DELETE /v1/tasks/{task}/modes/{mode}`
- What: a monitor's state; pause and resume a monitor ([ADR-940](940-monitor-mode.md) §7, added 2026-12-11: an orchestration write like stopping a session; questions and instructions to a monitor are `task prompt`)
  - Agent tool command (MCP server `orchestrator`): `monitor list`, `monitor show`, `task pause|resume`
  - Hub route: `GET /v1/monitors`, `GET` and `PUT /v1/tasks/{task}/monitor` (only `paused`: `403 forbidden` `paused_only` for any other field)
- What: ask the user
  - Agent tool command (MCP server `orchestrator`): in its own chat (no operation; mirrored to the user's linked Telegram chats, ADR-706)
  - Hub route: –
- What: attach a file it received (a picture or file sent over Telegram, or an attachment of a prompt its user reads) to a task it creates or prompts ([ADR-908](908-telegram-pictures-and-files-as-attachments.md); never a file of its VM: `--file` is refused in a session)
  - Agent tool command (MCP server `orchestrator`): `task create --attach`, `task prompt --attach`; the guest's own `telegram-prompt --session` for a Telegram file
  - Hub route: `PUT /v1/workgroups/{wg}/attachments/{object}/chunks/{index}`, `POST /v1/workgroups/{wg}/attachments/{object}/commit`

Plus `guide`, `search` and `status` (its own connection, a read) of the agent tool and the agent's own routes
(`/v1/agent/...`).

**Telegram (ADR-706, 2026-12-07).**
Its own chat has a second channel: the runner of its device mirrors every assistant
text of its main session to the Telegram chats its user linked explicitly, and a text from such a chat becomes a
`prompt` of its task that the orchestrator's own agent tool signs (`telegram-prompt --session`, a command line of the
guest, not of the model) – an instruction of its user like any other, marked as coming over Telegram.
Nothing of this
section changes: no operation, no tool, no route and no command of the model is added; the orchestrator cannot send
to Telegram itself; connecting a bot and linking an account are its user's steps in the web or those of the user's own
agent (`agent-platform telegram connect`, `link`; ADR-706 §§7-8); the orchestrator can do neither.
That the runner of its
device opens the bot token and handles the texts in plaintext is the deviation from E-62 / ADR-538 named in ADR-706
("Deviation from E-62 / ADR-538 (open owner decision)"): ADR-538 already places the bridge, its token and
`telegram.link` at the central executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits
for the owner's decision, and the deviation ends at the latest with P6, whose strip removes the credential cache the
bridge reads the record through; the chat texts it handles are session content under
ADR-538 §4a / P7 (D-538-3).
ADR-835 widens it: the same device downloads a linked account's voice messages with the
token (`getFile` and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's
guest, which transcribes it offline; the transcript becomes the prompt.
Whether this channel agrees with E-57 (content-free messages
to persons outside the platform) is pending the owner's [E-57](../KONZEPT.md#e-57) decision (ADR-706, [KONZEPT part D](../KONZEPT.md#d-offen)).

The mode routes judge the orchestrator's agent as every agent inside a platform session
([ADR-098](098-working-modes.md) §3): switching off is open, switching on only for a mode its own task passes on
(`way: inherited`); any other switch-on is `403 mode_needs_instruction`, whose way for a session is the operation
`task.mode` with the quote of the person's instruction – an operation the profile `orchestrator` does not allow (below).

**Written exception to rule [E-49](../KONZEPT.md#e-49) (provisional, until the owner decides):**
- *Case:* the hosted orchestrator cannot switch a working mode on at its person's instruction (other than the modes its
  own task passes on), while its person can in the web.
- *Reason:* a session switches a mode on only through the operation `task.mode` with the quote of the person's
  instruction (ADR-098 §3), and the owner fixed verbatim that the hosted orchestrator "darf ausschliesslich tasks
  erfassen und andere sessions managen" – the profile `orchestrator` allows no operation.
  Granting it one is the
  owner's decision.
- *Way for the person:* the orchestrator says so and points the person to the web (the task page, "Arbeitsweisen"),
  where the person switches the mode on (session rules, section "Hosted orchestrator").
- [KONZEPT.md part D](../KONZEPT.md#d-offen) lists the open decision with both variants.
- *Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md):* this exception has ended.
  [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) lets the hosted orchestrator switch a mode on for its person, and nobody is pointed to the web for it.

**Forbidden, enforced by the platform** (not only by the prompt):
- **No operation type at all**: the built-in profile `orchestrator` allows the empty set.
  Hub (H2b), runner and guest
  refuse every type (`rights_denied`, audited): every GitHub operation (issues, pull requests, merge, reviews, checkout,
  commit, push, comments), work VMs, the browser, test runs, scans, mail, `dfx.debug`, subagents, `human.question` and
  `human.approval`.
  Since a subagent cannot be started, no subagent works for it; a child of its task would be bound by
  the empty set as well (`profiles.for_task` keeps the name `orchestrator`).
- **No tool but the orchestration**: the guest offers neither `Read`, `Glob`, `Grep`, `Edit`, `Write`, `NotebookEdit`,
  `AskUserQuestion` nor `WebSearch`, and of the platform tools only `get_context`, `list_tasks`, `get_task`,
  `get_task_messages`, `get_notifications` and, since 2026-12-26, `read_skill` ([ADR-433](433-organization-skill-sets.md)) and
  `get_reference` ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md);
  `profiles.disallowed_tools`); the PreToolUse hook refuses every
  withheld tool as well (rule 2; `Write`/`Edit` with the sentence `write_orchestrator`, rule 5).
- **The agent tool**: in a session (session mode) it runs only the commands of the table
  (`agent_platform.relay.SESSION_ALLOWED`): no organization or workgroup command but the two reads below, no member,
  device, whiteboard, credential, billing, GitHub, test or community command and no generic `api` call
  (`not_in_session`, whose `next` names the commands of the table).
- **Amendment (2026-12-12, the owner's requirement)**: the hosted orchestrator "can act across the organizations its
  owner may act in" and "can run `task list --org <DFX org>`".
  It therefore reads its user's organizations and
  workgroups (`org list`, `wg list --org`), to capture a task where it belongs, and lists the tasks of any of them
  (`task list --org`, which the table already held).
  Both are reads: the hub's `ORCHESTRATION_WRITES` and the runner's
  relay limit stay as they are.
  The platform tools `list_tasks` and `get_task` of its session keep reading only the
  session's own workgroup (ADR-089, ADR-636); a task of another workgroup or organization is read with `task show` and
  `task list`.
- **The hub**: the agent of a hosted orchestrator's session passes only the writes of the table
  (`agent_hub.agents.scope.ORCHESTRATION_WRITES`, `403 forbidden` otherwise); its reads stay open, because reading a
  task's state and messages needs its user's logs, keys and rows.
  The client end of a VNC tunnel
  (`GET /v1/vnc/{request}`) is no read: its handler closes it for every agent paired to a platform session, also the hosted
  orchestrator's, unless it presents the person's one-time pass to that one screen (ADR-106 sections 3a and 3b).
  The hub recognizes that agent by the profile
  snapshot of the agent's own task (the built-in `orchestrator`, which this task never loses), not by
  `hub.hosted_orchestrator`, which names only the user's newest hosted task; so the agent keeps its limit until it is
  revoked (`agent_hub.agents.keys.resolve_agent`).
  Only this creation gives a task that snapshot (below), so it marks
  exactly the tasks created as a hosted orchestrator.
- **The runner**: the relay forwards for a session with the profile `orchestrator` only a read, an agent route and the
  writes of the table (`agent_runner.orchestrator.scope.relay_allowed`); every other request is refused before it
  reaches the hub.
- **After a resume**: the runner sends the profile with every start of the agent, also a resume on the session's own VM
  (`RequestAmender(on_resume=True)`); before, a resumed session's guest lost it.
- The profile can never be changed or cleared on this task (`PUT /v1/tasks/{task}/agent-profile` → `403 forbidden`,
  reason `orchestrator`, also for the user's agent), and no other task gets the built-in profile `orchestrator` by a
  change (the same refusal); no session gets it as the profile of a child either (`subagent.request` with
  `child_profile` `orchestrator` is `denied` with `rights_denied`, H2b of `agent_hub.operations.register`).
  The task's
  own snapshot decides (`hosted.locked`), not `hub.hosted_orchestrator`.
  Migration
  `0092_orchestrator_profile_hosted_only` aligns the stored snapshots with this rule (decision of this change): it
  gives the built-in `orchestrator` to every task created as a hosted orchestrator whose snapshot differs, and the name
  `orchestrator` to every child session of such a task whose snapshot has another name (with the child's operation
  types and read reach, as `profiles.store.for_task` names a new child), so the lock and every limit below apply to
  them, and renames that snapshot to `orchestrator_assigned` on every task not created as
  a hosted orchestrator and on every child session of such a task.
  A task counts as created so when its
  `task.create` audit row carries `orchestrator: true` (complete, because the audit is never shortened) or
  `hub.hosted_orchestrator` or `hub.hosted_orchestrator_task` names it.
  The one exception to an audit that is never shortened is ADR-063 §6 (the owner's decision of 2026-12-15); it removes
  only rows of `read.device.pull`, `read.session.get_operation` and `read.session.get_subagent_result`, so the
  `task.create` rows are untouched and this stays complete.
  The rename keeps the snapshot's operation types (none) and read reach.
  It lifts
  every limit bound to the name `orchestrator` alone: the lock of the profile (its writers change it as any other
  profile), the hub's limit of the session agents to `ORCHESTRATION_WRITES`, the runner relay's limit
  (`agent_runner.orchestrator.scope`), and in the guest the withheld tools (`Read`, `Glob`, `Grep`, `Edit`, `Write`,
  `NotebookEdit`, `AskUserQuestion`), the withheld web search, the reduced platform reads (`agent_guest.profiles`) and
  the harness block of the hosted orchestrator.
  Such a task's sessions are wider than before in these points and still
  request no operation type.
  The migration writes no audit row: the audit hash chain cannot be written from SQL; the
  change and its scope are recorded here.
- **Fixed instructions**: the harness of a main session with the profile `orchestrator` names it the user's hosted
  orchestrator and refers to the section "Hosted orchestrator" of the session rules (`images/harness/RULES.md`), which
  repeats the table above.
  Since #3125 they are the block "You are the user's hosted orchestrator" of `images/harness/RULES.md` and the topic `hosted-orchestrator` ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).
- Work of any kind is a task the orchestrator captures and instructs; those tasks run with the rights of their
  workgroup, not with this profile.
  The same session-mode command list applies to a main orchestrator a user makes by
  hand (ADR-082 §6), whose agent tool is the same program.

### 3a. How it handles directives and decisions (directives of the owner, 2026-12-01)
Since #3125 the section and the brief named here are the role block and the topic of section 3.

Two directives of the owner, part of the fixed instructions (the section "Hosted orchestrator" of the session rules and
the harness brief), not of [KONZEPT.md](../KONZEPT.md):

1. A new directive of the owner becomes a task at once, captured on agent.dfx.swiss and instructed with the owner's
   words verbatim; a note alone is not enough, and a directive goes into a concept file only on the owner's explicit
   wish.
   Owner's decision of 2026-11-26, verbatim: „keine neuen regeln im konzept, einfach direkt umsetzen mit einer
   agent lane"
2. The orchestrator makes the implementation decisions itself (exceptions, hosts, providers, build paths and the like)
   and records each with its reason in the prompt of the task it concerns; it asks the owner only for business
   decisions, in its own chat (which its user may also read and answer over Telegram, ADR-706).
   Verbatim: „ich verstehe nicht warum du das fragen musst, du bist doch für die umsetzung
   zuständig nicht ich"

Both stay inside section 3: the orchestrator implements by capturing and instructing tasks, never by doing the work.

Point 2 is amended by [ADR-989](989-orchestrator-decides-obvious-choices-itself.md) (the owner's directive of
2026-12-11): an obvious or professional choice, or one that follows from the owner's instructions, is decided and acted
on at once, recorded and reported, never asked; only a real business decision with materially different consequences
is asked, one question at a time with a recommendation.

### 4. Hosted and lasting: a pause and a VM switch keep it
"No context checkpoint" (ADR-082 §6.6) concerns the **workgroup key**: a checkpoint sealed under `WK` would show the
orchestrator's reads of all the user's organizations to every reader of that workgroup.
It stays: the orchestrator
session still writes no context checkpoint.
Instead:

- **Pause** (idle suspend, a device restart, a release of the runner): the session's VM is stopped and
  kept, so the orchestrator's keys stay where they were – on the VM's disk on the executing device, never anywhere
  else.
  The hub **does not revoke the hosted orchestrator when its session is suspended** (`hosted.keeps_on_suspend`;
  stopped and failed still revoke, as does every other session orchestrator at a suspend - since the owner's decision
  of 2026-12-22 except a main session that ended by itself, whose orchestrator the next main session of the same task
  takes over on the same device without a new approval, [ADR-940 §7](940-monitor-mode.md) amendment).
  The guest keeps a claimed
  orchestrator whose session is paused when its control process starts again and serves the agent tool's MCP server
  once the session runs; the session's agent is then reloaded with the second MCP server between turns.
  No new
  approval.
  A pause whose VM keeps running (a billing, model or golden pause suspends only the agent's unit; the runner
  resumes it on the same VM - a golden pause only when the session is woken before the switch moves it, which
  otherwise takes it to the new guest, below) keeps the claim and the tool's server as well; every launch of the claimed
  orchestrator's session carries the second MCP server (`agent_guest.orchestrator.launch_configs`), which the guest
  serves while the session starts, so the resumed agent has its tools from its first turn (before 2026-12-12 it ran
  without them until the session was stopped).
- **VM switch** (a new golden, ADR-093): before a running VM goes away and at every reconcile after the claim, the
  runner reads the claimed orchestrator's state from the guest (`POST /v1/sessions/{id}/orchestrator/export`, the agent
  tool's state directory: its key pair, pinned keys and small records) and seals it **under the user's credential key
  `CK_epoch`** – the key of the user, not of a workgroup – bound by its AAD to the session, the pairing, the owner and
  the epoch (`runner.orchestrator_state`, migration `0049`).
  The row stays on the device; it never goes to the hub
  (an open deviation from [E-78](../KONZEPT.md#e-78), no permission).
  A
  paused orchestrator session whose state is kept is vouched for (`orchestrator.state` retire hook), so the golden
  switch moves it; once the hub orders the restore (below) the runner opens the state and the new guest takes it
  (`.../orchestrator/import`): the same agent continues, no new approval.
  The conversation continues from the task's
  messages (the session has no transcript checkpoint by design).
- **The claim is measured, the hub orders the restore (change of 2026-12-12).**
  Observed in production 2026-12-12:
  after a golden switch the hosted orchestrator's agent stayed active at the hub while the new VM served no claim, so
  every Telegram text was held and then not delivered, the session had only read tools, and the page skipped the
  pairing because the hub's status said `running`.
  Owner's requirement, verbatim: „es darf nicht sein dass ein vm
  wechsel zu einer verlorenen verbindung führt!"
  Decided, within the device-only state above (kept working, not
  extended): the runner keeps the state again whenever the guest's state changed (not only the read at the claim) and
  before the golden switch pauses the session; a session with a handed-over orchestrator whose state is not kept is
  never moved by the golden switch, also not by a switch by hand or of an outgrown guest (a binding hold).
  At every
  reconcile the runner measures the claim in the session's VM and reports a change to the hub (outbox item
  `orchestrator_claim`); the hub stores it (`hub.agent.vm_claim`), answers the status `connecting` while the claim is
  `missing`, and orders the restore (`orchestrators` step `restore`), which the guest of the new VM takes and then
  serves the tool's MCP server, so the orchestrator's tools and its Telegram channel come back by themselves.
  The device
  decides none of this (rule E-76, ADR-820): it measures and carries out the hub's order.
  A claim that is missing and
  that nothing kept can restore is `lost`: the hub revokes the agent (`session_ended`), so the page "Orchestrator"
  connects the session anew instead of showing a running orchestrator that serves nothing.
  A kept state that cannot be
  opened on this device - one that does not open (`state_invalid`) or one sealed under a credential key epoch the
  device does not hold (`cred_key_missing`) - is nothing kept: the device reports it missing with nothing kept.
  The hub
  also bounds a restore that keeps failing: a claim still `missing` `RESTORE_BOUND_SECONDS` (1800 s) of ordered restore
  becomes `lost` and revokes the agent - at the next report, else by the job `agents.restore_bound` (every 60 s), since
  the device reports a claim only when it or its outcome changed.
  The bound counts only while the hub orders the
  restore, that is while the session is `working` or `idle`: it runs from the later of the hub's time of the first
  `missing` report and the session's last return into `working` or `idle` (`hub.agent.vm_claim_missing_since`, cleared
  by a `claimed` report, restarted by the resume), and a paused session (credit, quota, idle suspend) is never revoked
  by it - the device keeps the state, and after the resume a further full bound applies.
  The bound is the hub's, never
  the device's. The device view of
  the session (`GET /v1/device/sessions/{id}/orchestrator`) names the stored claim (`pairing.claim`: `claimed`,
  `missing` or null): the Telegram channel answers a text "reconnecting" at once (ADR-706) only for an `active`
  pairing whose claim the hub stores as `missing`; without that measurement - the first connection, a claim that
  failed in the guest, a hub before the field - the text is kept as before.
  The page waits while the status is
  `connecting` with the reason `claim_missing` and starts no pairing, and only one tab of the browser starts the
  orchestrator at a time (a Web Lock).
- **No prompt before the orchestrator's tools are back (change of 2026-12-26).**
  Observed in production on 2026-12-26: after a move the session resumed at 09:48:04Z and answered prompts at 09:48:10Z and 09:48:32Z without the orchestrator's tools, because its claim was `restored` only at 09:48:35Z.
  The owner ordered that no prompt reaches the hosted orchestrator before the restore has ended, with a bound and with a visible reason when it fails.
  - The hub decides the rule and the device applies it (rule E-76): the device state names `orchestrator_gate` `{hold_s, since}` on the hosted orchestrator's main session (`hosted.prompt_gate`) while its agent is active.
  - Right after a move the hub still stores `claimed` from the former VM, so no stored claim lets a prompt through.
    The device lets one through only when it found or put the claim in the VM the session runs on now (`runner.orchestrator.confirmed_vm_id`).
  - While the claim is not confirmed there, no prompt of any kind is handed over: not one of a person, of Telegram, of the platform or of a continuation.
    Each stays where its sender keeps it, in its order, and goes out once with its own prompt ID after the confirmation.
  - The resume after a move therefore carries no prompt, and the guest takes the import while the session waits in its terminal, also after a start with a new conversation.
    The guest types the first prompt only after the relaunched agent listed the orchestrator's tools, because a served tool the agent has not read yet is as missing as before.
  - The bound is 180 s (`hosted.PROMPT_HOLD_SECONDS`), counted on the device from the first prompt held in the present VM, and a restart of the runner does not start it again.
    The restore took 31 s in the observed case (a measurement every 30 s, a report, the hub's order and the import), so the bound leaves about six times that.
    It stays below the 300 s after which the hub's watchdog ends a session that takes no prompt.
  - After the bound, and at once when the claim is `lost`, prompts are handed over with a sentence in their sender line that says since when the tools are missing and that the session must say so in its answer.
    The runner's log names each such prompt, and the status names `claim_missing` or `claim_lost` with its `since`.
    So a prompt is neither lost nor silent for ever, and the restore itself goes on within its own bound.
  - A first pairing, every other session, an older hub and an older guest behave as before.
    An older guest takes no import before the first prompt, so holding that prompt would only delay it.
  - Residuals, stated: a pause and restart of the session in the same VM is not held, because its claim is confirmed there.
    The wait for the listed tools is kept in the guest's memory, so a restart of the guest's control process ends it.
- Why `CK` and why only on the device: `CK` is the user's own key; its readers are the user, the user's agent and the
  devices eligible for the user's credentials (`key-model.md` §2) – the same devices that already hold the user's
  GitHub and model credentials.
  Keeping the sealed state only in the executing device's store adds no reader beyond
  the device that already sees the VM at run time (ADR-082 §8, accepted residual).
  The hub never holds it.
- Residuals, stated: a move to **another device** (failover) does not carry the state – the device-local row is not
  there –, so the next click on "Orchestrator" sets the orchestrator up again in the background (§2, no dialog).
  Since 2026-12-24 every placement prefers the device that keeps the state, and a session elsewhere leaves it there
  for up to 30 days ([ADR-940 §7](940-monitor-mode.md), amendment of 2026-12-24).
  The
  conversation itself does not move (no transcript checkpoint); the session continues from the task's messages.
- **No lifetime (owner decision of 2026-12-19).**
  The hosted orchestrator is never ended because time passed, idle or working.
  Observed in production: after the pairing reload, the guest's unit of the orchestrator's main session ended after 8 h
  ("Service reached runtime time limit", the main sessions' `RuntimeMaxSec=8h` of 05-runner.md section 4.3); the agent
  exited, the hub revoked it (`session_ended`), a monitor started another, unpaired session and Telegram answered
  `orchestrator_not_connected`.
  The finite lifetime of its unit was the defect; the idle suspend left only a paired session alone, so before its
  pairing it was also paused after the idle time.
  Decided: the runner starts the main session the hub marks `orchestrator_kept` (`hosted.keeps_on_suspend`, the hub's
  decision, rule E-76) with `limits.runtime_unbounded` (`agent_runner.sessions.lifetime`) - at its first start before
  the pairing, at a start set up again or after a failover, and at every resume on its own or another VM (a pause, a
  golden switch, a move) -, and a guest with the change `ORCHESTRATOR-LIFETIME` gives its unit
  `RuntimeMaxSec=infinity`; the pairing reload relaunches it with the limits of that start.
  The idle suspend leaves a session the hub marks alone as well, also before its pairing (`prompts.deliver.suspend_idle`).
  No finite cap is raised, nothing restarts or pings it, and no user, model, task text or rights profile can choose it.
  Unchanged: every other main session (8 h), every subagent, every other orchestrator role, the turn bound of the piped
  second program (`runtime_max_sec`), stops and revocations, the billing, model and golden pauses (the golden switch
  still pauses the session to move its VM) and the memory, CPU and task bounds.
  An older guest's contract has no such field, so a hosted orchestrator on an older golden still ends after 8 h until
  the golden switch moves it to a golden with the change; a unit already running keeps the limit it was started with
  until its next launch.

### 5. What the owner enters in the agents' guide
The agents' guide (then a protected file with copies; since ADR-492 its one source `src/agent_platform/guide.md`) was
maintained by the owner; the lines for it are named in the pull request.

## Change of 2026-12-04: the orchestrator runs on the normal subscriptions
Owner's words of 2026-12-04, verbatim: „Du schreibst oben irgendwas von Orchestrator und dein privates Abo.
Das hat
nichts miteinander zu tun.
Also der Orchestrator soll ganz normal laufen, nichts privates Abo."

**Amended by [ADR-912](912-orchestrator-reads-code-and-web-pages.md) §4 (2026-12-10):** hub and runner recognize the
hosted orchestrator by the profile name `orchestrator` alone, not by "no operation type"; a session wrongly marked so
runs with the profile the hub sends under that name.
Where this section and "Consequences" say "(no operation type)"
or "can do nothing but orchestrate", ADR-912 §4 applies instead.

Observed: the user's hosted orchestrator (task 01a23640) was `suspended` with `model_quota_exhausted` from
2026-12-02T12:56Z on and never continued, while the page said "Orchestrator wird gestartet … / Die Sitzung startet".
Causes: (1) the task lies in the user's private organization (§1), which the platform's pool of subscriptions never
serves (`org_operator_subscriptions`, ADR-079), so the model access walk (`agent_runner.model.access`) left it only the
user's own subscription and paused it whenever that one was used up; (2) a session paused for quota while it was idle
stays suspended until its next prompt (`agent_runner.model.fallback`), and the page sent none: it waited for a
"running" session, read only the raw session state and called everything else "starting".

Decision:
- The orchestrator's task stays in the private organization (its chat and its reads stay sealed for the user alone,
  ADR-082 §9.6, §4 above; since ADR-706 the same conversation also reaches the Telegram chats the user linked to
  their own bot, a second channel of that chat, "Telegram" above).
  Its **model access** is re-scoped: a main session whose effective profile is the built-in
  `orchestrator` (no operation type) in the private organization of its owner in the verified log (private, the owner
  its only active user member: `orgs.book.private_refusal`, the test of the main orchestrator's keys) takes the pool
  (further subscriptions with `use: pool`, until 2026-12-27 also token files, `model.operator`) **of the first organization (by ID) of the owner that the
  pool serves** (`agent_runner.model.hosted.pool_org`) - never the owner's own subscription or API key and never
  `platform` (that budget is the private organization's).
  The pool's own rules apply: the most room first, a pause
  with `model_quota_exhausted` only while every entry is used up, continued by itself at the earliest release; the
  pause rules of task 01a2421b apply as to every session of that organization.
  The renewal (`model.gateways`) and the
  used-up check (`model.fallback`) judge the bound session for that organization too (`hosted.org_for`).
  (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §2, §3 and §10, 2026-12-08, rule
  E-73: the hub applies this rule unchanged and chooses the organization and, among its subscriptions, the one
  the rule of [KONZEPT E-73](../KONZEPT.md#e-73) names (`agent_hub.models.access`); the runner chooses nothing - `hosted.pool_org_of`, `pool_org` and
  `org_for` are removed - and only checks the ordered entry against the organizations the session may be served for
  (`agent_runner.model.hosted.served_for`).
  Waits and their release are the hub's as well.)
- **Billing** stays the task's (KOR-31): the usage is booked on the private organization (its origin is the pool,
  `operator`) and the private organization's credit rules hold the session as for every session of a platform device;
  the pool organization's grant decides only which subscriptions may serve the owner - as for the owner's own sessions
  in that organization, which the pool serves anyway.
  The usage per person (ADR-103) names the owner.
- **What the hub decides**, stated (00-overview.md B2): which session is the hosted orchestrator comes from the profile
  the hub lists; no record this device verified marks the task.
  Everything that widens the access comes from this
  device's verified logs (the private organization with the owner as its only user, the owner's membership in the pool
  organization, the pool's grant).
  A hub that marks another main session of that private organization as
  `orchestrator` therefore moves only a session of a member of the pool organization onto that pool, and the session
  then runs with the profile `orchestrator` (no operation type, no file tool, no web search; applied by runner and
  guest): the most it gains is a session that can do nothing but orchestrate.
  A user who belongs to no organization the
  pool serves keeps the walk of every session.
- §1a: the page shows the hub's computed status and continues a paused orchestrator (above).
- The stale reading of the user's own subscription (quota readings of 2026-12-01) is no longer a cause here: the
  orchestrator does not use that subscription.

## Consequences
- Hub: `hub.hosted_orchestrator` (migration `0053`), `agents/hosted.py`, `POST /v1/tasks` `orchestrator`,
  `GET /v1/me/orchestrator` (read audit `read.me.orchestrator`), the profile lock, the gesture exception and the
  suspend rule, the route allow-list of the hosted orchestrator's agent (`agents.scope`).
  The built-in profile
  `orchestrator` (`profiles.model`, no operation type).
- Guest: the file-tool lock of the profile `orchestrator`, the harness block, the pause rule, export and import.
- Runner: `runner.orchestrator_state` (migration `0049`), `orchestrator.moves`, the retire hook `orchestrator.state`.
- Web: the menu entry, `/orchestrator` (lazy), `core/agents/hosted.ts`.
- Rollout: hub first (an older runner ignores what it does not know; an older guest still gets the profile's
  operation lock from hub and runner, the file-tool lock needs the new golden), then runners, then the golden.
  An older
  hub refuses `orchestrator: true` (`400 request_invalid`): the page shows the refusal and nothing is created.
- Rollback behind migration `0053`: the table is ignored by the older hub; the hosted orchestrators stay ordinary tasks
  with the profile `orchestrator`; their agents follow the older rules (revoked at the next suspend).
- Migration `0092_orchestrator_profile_hosted_only` changes data only (§3): it gives the built-in `orchestrator` back
  to tasks created as a hosted orchestrator whose snapshot differs and its name to their child sessions with another
  snapshot name, and renames it on tasks not created
  as a hosted orchestrator and their child sessions to `orchestrator_assigned`: that keeps their operation types (none)
  and read reach and lifts the limits bound to the name `orchestrator` (§3 lists them); a rollback keeps both
  snapshots, which the older hub, runner and guest apply as before (the renamed one as the same profile without those
  limits).
- Telegram (ADR-706): the hosted orchestrator's conversation gets a second channel – the user's own bot
  (`telegram_bot` record, `hub.telegram_bot_use`), explicitly linked accounts, inbound texts as prompts its agent tool
  signs, every assistant text mirrored by the runner.
  Its rights stay those of §3; the bot's one destination is the user's
  hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also when closed; ADR-706 §10).

## Alternatives considered
- A checkpoint of the whole conversation sealed under `CK` and stored at the hub: the hub would hold an object only the
  user's clients and eligible devices open, but the restore path of the context checkpoints (`WK`-sealed, read by the
  workgroup's devices) would need a second key kind in manifest, store and restore; the conversation is recoverable
  from the task's messages.
  Not built.
- Drawing new keys on the new VM and re-approving in the background: needs the user's unlocked browser, so the
  orchestrator would wait for the user after every switch.
  Rejected.
- A text-only rule ("do not develop"): the owner asked for technical enforcement.
  Rejected.

## Deviation from DESIGN.md
None beyond ADR-001.
