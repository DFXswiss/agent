# ADR-111: The hosted orchestrator – one menu entry, set up in the background, kept across a pause and a VM switch, and it orchestrates only

Status: Accepted (2026-11-30)

Builds on [Idee 34](../KONZEPT.md#k-idee-34) ("ein delegierter Hauptorchestrator pro Nutzer … auf DFX-Hardware oder
lokal … nur kontrollierte Plattformoperationen"), [ADR-082](082-agent-own-identity.md) §6 and §9.6–§9.9 (a running main
session of the user's own task in the user's private organization on a platform device becomes the main orchestrator)
and [ADR-094](094-rights-profiles-and-agent-roles.md) (rights profiles). Deviates from Idee 34 and ADR-082 §6.3/§6.4
in the approval gesture (§2, a decision of the owner) and from ADR-082 §6.6 and §9.9 in the end of the orchestrator at
a pause (§4). Specification: [11-agent-access.md](../spec/11-agent-access.md) §11a, [05-runner.md](../spec/05-runner.md)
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
- The main navigation has the entry **Orchestrator** for every signed-in user: first in the menu, in the bar on a
  phone. It opens `/orchestrator`, a lazily loaded page that shows only the progress ("Orchestrator wird gestartet …"
  and the current step) and then opens the orchestrator's task page, whose default tab is the Claude Code view
  (ADR-105).
- The page runs `core/agents/hosted.ts`: `GET /v1/me/orchestrator` names the user's hosted orchestrator (its task, the
  task's newest main session and that session's orchestrator agent). Without one, the browser creates it: a task in
  the default workgroup of the user's private organization (verified log: private, founded by the user, no other active
  user member) with a fixed first prompt and **`orchestrator: true`** in `POST /v1/tasks`. Then it waits for the main
  session to run and, unless its agent is active already, approves it (§2). A task whose main session ended gets the
  first prompt again, which starts a new main session of the same task.
- **Exactly one per user** at the hub: `hub.hosted_orchestrator` (primary key `user_id`, unique `task_id`), written in
  the transaction that creates the task. A second one is `409 id_conflict` while the first task is not closed; a closed
  one is replaced. Outside the user's private organization `409 orchestrator_unavailable` (`not_private`); never
  together with an analysis or as a captured task (`400 request_invalid`). The audit row `task.create` carries
  `orchestrator: true`.
- "Exactly one main orchestrator" (Idee 34, ADR-082 §3) holds as before: the hosted orchestrator's agent is a session
  pairing like any other and replaces a local main orchestrator, and a later pairing of either form replaces it.
  Revocation is unchanged (settings, `agents revoke`, the end of the session); its requests are audited as
  "Agent of <user>".
- Billing and the choice of subscription are those of every session of the task (KOR-31, ADR-090): the task is an
  ordinary task of the user.

### 2. The approval runs in the background (decision of the owner)
Owner's decision, verbatim: „das muss automatisch im hintergrund passieren" – meant are the creation and the approval
of the orchestrator. So:

- There is **no dialog and no further passkey gesture**. The approval is the existing passkey sign-in of the browser
  session, i.e. its **unlocked identity**: only that identity signs the delegation certificate, the batches with the
  replacement and the handover. If the sign-in has expired, the normal sign-in applies (`/orchestrator` needs the
  unlocked identity like every protected route) and the page continues afterwards.
- The hub accepts the confirmation `POST /v1/me/agents` of a pairing of the **main session of the user's own hosted
  orchestrator** from the user's browser session without the pairing-tagged login (`hosted.skip_gesture`). For every
  other pairing the gesture stays as it is (ADR-056, ADR-082).
- What stays: only the person's browser session requests, confirms and hands over (an agent – also the user's own –
  and a device get `403 forbidden`, ADR-082 §6.4); only in the user's own private organization and on an active
  platform device (§9.6); the browser checks the private organization in the verified log, the keys' fingerprint and
  the device's signature over it under the device key of the verified platform log (`pairing_mismatch` stops the
  start); the runner checks the user's signature over the handover; exactly one; audit; revocation.
- This deviates from the explicit passkey step of Idee 34 ("mit Passkey bestätigt") and ADR-082 §6.3, §6.4 and the
  threat table of 11-agent-access.md §11 ("the confirmation needs the pairing-tagged passkey login"). Residual risk,
  stated: a script running in the signed-in, unlocked browser tab could now make the user's hosted session the main
  orchestrator without a gesture. Such a script can already sign anything as the user (the identity is unlocked in
  that tab), so the gesture protected nothing the unlocked tab does not already hold; it was a second confirmation of
  intent, which the owner gives up for this one session kind. [Idee 34](../KONZEPT.md#k-idee-34) stays unchanged.

### 3. It orchestrates and does nothing else: the profile `orchestrator`
- The task gets the **built-in rights profile `orchestrator`** (ADR-094) at its creation. Its operation types are the
  classes `read`, `write`, `delegate`, `ask` and `merge` **without** the types that bring code into the workspace or
  change it (`contracts/ops/classes.json` `workspace`: `github.checkout`, `github.commit`, `github.push`,
  `github.create_branch`, `github.merge_base`); reach `all`. Not in it: the class `run` (work VMs, the platform
  browser, `test.run`), `scan` and `review` (the work of other sessions).
- **Tools of the orchestrator** therefore: the read tools of the platform (`get_context`, `list_*`, `get_task`,
  `get_task_messages`, `get_whiteboard`, `get_notifications`, `get_operation`, `get_usage`, `list_audit`,
  `get_metrics`, `get_subagent_result`, `dfx_debug`); `request_operation` for the types above (GitHub reads, issues,
  comments, pull-request text and state, `github.create_pull_request` of an existing branch, `github.merge`,
  `task.set_title`, `mail.find`, subagents, `human.question`, `human.approval`); `Read`, `Glob`, `Grep` in its
  workspace; and the agent tool's MCP server `orchestrator` (`search`, `run`; the commands of
  `agent_platform.relay.SESSION_ALLOWED`): create tasks, prompt them, read and follow them, close them, members,
  workgroups, devices, whiteboards, audit – the user's controlled platform operations. Not offered at all: `Edit`,
  `Write`, `NotebookEdit`, every `workvm_*` and `browser_*` tool, `Bash` and every other tool (as for every session).
- **Enforced by the platform, not by text** (three places, as ADR-094 §3):
  - hub (H2b) and runner refuse every operation type outside the profile (`rights_denied`, audited);
  - the guest does not offer `Edit`, `Write`, `NotebookEdit`, the work VM and browser tools to a session with the
    profile `orchestrator` (`--disallowedTools`), and its PreToolUse policy denies `Write` and `Edit` of such a session
    with the fixed sentence `write_orchestrator` (rule 5);
  - the profile can never be changed or cleared on this task (`PUT /v1/tasks/{task}/agent-profile` → `403 forbidden`,
    reason `orchestrator`, also for the user's agent), and a subagent of the orchestrator keeps the name
    `orchestrator` with at most its rights (`profiles.for_task`), so the guest withholds the file tools from it too.
- **Fixed instructions**: the harness of a main session with the profile `orchestrator` names it the user's hosted
  orchestrator and refers to the section "Hosted orchestrator" of the session rules (`images/harness/RULES.md`): it
  creates tasks where the work belongs, follows them, instructs them, has their results reviewed, merged and released
  through the platform operations, reports to the user and asks the user where only a person decides; it develops
  nothing itself (no code changes, no checkout to edit, no test runs of its own).
- Work that needs a checkout, a commit, a work VM or a test run is a task of its own in the right workgroup, created and
  instructed through the agent tool; those tasks run with the rights of their workgroup, not with this profile.

### 3a. The orchestrator mode of E-46 (addition)
[E-46](../KONZEPT.md#e-46) asks for an orchestrator mode on the harness level: only monitoring and instructing,
"Alle anderen Funktionen und Tools sind gesperrt". It adds to this profile, without a second one:
- **The hook denies every withheld tool**, not only `Write` and `Edit`: a tool that `profiles.disallowed_tools`
  withholds from the session (the work VM, browser and debug tools without their type, `NotebookEdit`, `WebSearch`) is
  denied by the PreToolUse hook with rule 2 (`tool_forbidden`) before every other rule. Before, those tools were only
  left out of the offer (`--disallowedTools`). This holds for every profile.
- **No `WebSearch`** for the profile `orchestrator` (like `analysis`): it is not a function for monitoring or
  instructing sessions.
- **The profile survives a pause.** A resume of a suspended session on its own VM sent no profile (the request
  amenders ran only for a moved session), so the guest of the hosted orchestrator – kept across every pause, §4 –
  forgot the profile and offered and allowed `Write` and `Edit` again. A request amender may now hold for every start
  (`RequestAmender.on_resume`); the profile amender does.
- Open for the owner (E-46 says more than this profile, the two requirements read differently): issues, comments,
  pull requests and `github.merge`, `human.question`/`human.approval`, `task.set_title`, `mail.find`, `dfx_debug`,
  the GitHub reads, `Read`/`Glob`/`Grep` in the workspace and the management commands of the agent tool stay allowed
  here; whether any session (not only the hosted one) can be put into the mode is not built. Nothing of that is
  changed until the owner decides.

### 4. Hosted and lasting: a pause and a VM switch keep it
"No context checkpoint" (ADR-082 §6.6) concerns the **workgroup key**: a checkpoint sealed under `WK` would show the
orchestrator's reads of all the user's organizations to every reader of that workgroup. It stays: the orchestrator
session still writes no context checkpoint. Instead:

- **Pause** (idle suspend, a device restart, a release of the runner, a billing pause): the session's VM is stopped and
  kept, so the orchestrator's keys stay where they were – on the VM's disk on the executing device, never anywhere
  else. The hub **does not revoke the hosted orchestrator when its session is suspended** (`hosted.keeps_on_suspend`;
  stopped and failed still revoke, as does every other session orchestrator at a suspend). The guest keeps a claimed
  orchestrator whose session is paused when its control process starts again and serves the agent tool's MCP server
  once the session runs; the session's agent is then reloaded with the second MCP server between turns. No new
  approval.
- **VM switch** (a new golden, ADR-093): before a running VM goes away and at every reconcile after the claim, the
  runner reads the claimed orchestrator's state from the guest (`POST /v1/sessions/{id}/orchestrator/export`, the agent
  tool's state directory: its key pair, pinned keys and small records) and seals it **under the user's credential key
  `CK_epoch`** – the key of the user, not of a workgroup – bound by its AAD to the session, the pairing, the owner and
  the epoch (`runner.orchestrator_state`, migration `0042`). The row stays on the device; it never goes to the hub. A
  paused orchestrator session whose state is kept is vouched for (`orchestrator.state` retire hook), so the golden
  switch moves it; when the session runs on the new VM the runner opens the state and the new guest takes it
  (`.../orchestrator/import`): the same agent continues, no new approval. The conversation continues from the task's
  messages (the session has no transcript checkpoint by design).
- Why `CK` and why only on the device: `CK` is the user's own key; its readers are the user, the user's agent and the
  devices eligible for the user's credentials (`key-model.md` §2) – the same devices that already hold the user's
  GitHub and model credentials. Keeping the sealed state only in the executing device's store adds no reader beyond
  the device that already sees the VM at run time (ADR-082 §8, accepted residual). The hub never holds it.
- Residuals, stated: a move to **another device** (failover) does not carry the state – the device-local row is not
  there –, so the next click on "Orchestrator" sets the orchestrator up again in the background (§2, no dialog). The
  conversation itself does not move (no transcript checkpoint); the session continues from the task's messages.

### 5. What the owner enters in the agents' guide
`docs/platform/agents.md` and its copies are maintained by the owner; the lines for it are named in the pull request.

## Consequences
- Hub: `hub.hosted_orchestrator` (migration `0047`), `agents/hosted.py`, `POST /v1/tasks` `orchestrator`,
  `GET /v1/me/orchestrator` (read audit `read.me.orchestrator`), the profile lock, the gesture exception and the
  suspend rule. The built-in profile `orchestrator` (`profiles.model`) and `classes.json` `workspace`.
- Guest: the file-tool lock of the profile `orchestrator`, the harness block, the pause rule, export and import.
- Runner: `runner.orchestrator_state` (migration `0042`), `orchestrator.moves`, the retire hook `orchestrator.state`.
- Web: the menu entry, `/orchestrator` (lazy), `core/agents/hosted.ts`.
- Rollout: hub first (an older runner ignores what it does not know; an older guest still gets the profile's
  operation lock from hub and runner, the file-tool lock needs the new golden), then runners, then the golden. An older
  hub refuses `orchestrator: true` (`400 request_invalid`): the page shows the refusal and nothing is created.
- Rollback behind migration `0047`: the table is ignored by the older hub; the hosted orchestrators stay ordinary tasks
  with the profile `orchestrator`; their agents follow the older rules (revoked at the next suspend).

## Alternatives considered
- A checkpoint of the whole conversation sealed under `CK` and stored at the hub: the hub would hold an object only the
  user's clients and eligible devices open, but the restore path of the context checkpoints (`WK`-sealed, read by the
  workgroup's devices) would need a second key kind in manifest, store and restore; the conversation is recoverable
  from the task's messages. Not built.
- Drawing new keys on the new VM and re-approving in the background: needs the user's unlocked browser, so the
  orchestrator would wait for the user after every switch. Rejected.
- A text-only rule ("do not develop"): the owner asked for technical enforcement. Rejected.

## Deviation from DESIGN.md
None beyond ADR-001.
