# ADR-1750: Full parity of platform actions between a user's local agents and the hosted orchestrator

Status: Accepted (2026-12-19); sets the target that [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) moved towards, and turns every remaining difference between a locally connected agent and the hosted orchestrator of the same user into an implementation gap (section 4).
It changes no permission, no runtime behaviour, no secret and no security control by itself.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): both kinds of agent are also equal to their person.
Section 5 and gap G1 are superseded where they ask an agent with full access for the person's confirmation, and so is the sentence that personal confirmations stay required of both; the agent's own signature takes that place, for both kinds alike.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, groups A to D).

- [KONZEPT](../KONZEPT.md): [E-49](../KONZEPT.md#e-49), [E-55](../KONZEPT.md#e-55), [E-74](../KONZEPT.md#e-74), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: For the same user, every platform action on agent.dfx.swiss is available to a locally connected agent (also Codex) and to the hosted orchestrator alike, with the same capabilities, scope, approvals and results; the connection origin alone never grants or denies a platform action.
  Personal confirmations and hardware-backed proofs stay required, equally for both.
  Every restriction that still treats the two differently is an implementation gap against this target, never a permanent exception and never a permission to bypass a control.

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-19

The order of the task, verbatim: "Owner decision: full parity on agent.dfx.swiss between a user's locally connected agents (including Codex) and their hosted platform orchestrator."
It names the normative text, recorded unchanged in section 1, and its limits: platform actions only, not unrelated functions of the local computer; conflicting historical restrictions, ADR-1528 and the merge rules included, are implementation gaps against the target, not permanent exceptions or an authorization to bypass controls; no permission, runtime, secret or security change.
[E-91](../KONZEPT.md#e-91) records it.

## Context

- [E-49](../KONZEPT.md#e-49) makes an agent equal to its user, with written exceptions only.
- [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17) gave the hosted orchestrator its user's routes, but kept a list of steps from it that a locally connected agent of the same user still takes (ADR-1528 section 3), and kept its session operations limited (ADR-1528 section 4).
- [docs/platform/agent-parity.md](../agent-parity.md) and `tests/platform/test_agent_parity.py` hold the parity of the web client and the agent tool; nothing yet holds the parity of a local agent and the hosted orchestrator.
- A locally connected agent may run any agent program of [E-81](../KONZEPT.md#e-81), Codex included; the program does not change which platform actions it has.

## Decision

### 1. The rule

For the same user, every action available on agent.dfx.swiss to a locally connected agent MUST be equally available to the hosted platform orchestrator, and vice versa.
With the same user rights, resource, state and inputs, both MUST have the same effective capabilities, scope, approval requirements and results.
Connection origin alone MUST NEVER grant or deny a platform action.
This applies to all existing and future reads, writes, administrative actions and tools.
A missing tool, an extra manual step or delegation required only on one side is a parity defect.
Required personal confirmations and hardware-backed proofs must remain equally enforced for both.

### 2. Scope

- A platform action is an action on agent.dfx.swiss: a route of the Agent API, a command of the agent tool that calls it, and an operation of the platform that acts for the user.
- A locally connected agent is any agent the user paired from a computer of their own (ADR-056, ADR-432), whatever program runs it, Claude Code and Codex alike.
- The hosted orchestrator is the user's one hosted orchestrator of [ADR-763](763-one-hosted-orchestrator-per-user.md).
- Out of scope are the functions of the local computer that are no platform action: its files, shell and programs, pairing or registering that computer, making it a device, its terminal windows and screens, and the setup of the laptop bridge on that laptop (the commands ADR-1528 section 3 names in its last paragraph).
  What the hosted orchestrator does with its own sandbox and workspace is out of scope in the same way.
- The rule compares the two kinds of agent of one user; it does not widen what the agent of a task session may do ([E-72](../KONZEPT.md#e-72)).

### 3. What parity never changes

- A personal confirmation of the person (a passkey gesture, a fresh proof of a sign-in method of the account, an approval of the person) and a hardware-backed proof are required of both sides alike.
  For DFX these include the per-device age keys and the YubiKeys; neither side gets a path without them that the other lacks.
- Closing a gap never removes or weakens such a control: where one side needs a confirmation today and the other does not, the gap is closed by the same requirement on both sides, unless the owner decides that neither needs it.
- The user's rights, the hub's checks, the audit with the acting agent and the merge rules ([ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md)) hold for both alike: no platform merge path exists for one side that the other lacks, and neither side merges where the hub or a person merges.
- This ADR grants nothing by itself: until a gap of section 4 is closed by its own change, the built behaviour stays as it is, and no agent uses the rule to go around a refusal.

### 4. Implementation gaps

Each item is a known difference between the two sides at `develop` d5b9c6c; it stays open until a change closes it on both sides, and [KONZEPT part D](../KONZEPT.md#d-offen) lists them.

- G1, ADR-1528 section 3 (`agents.scope.ORCHESTRATOR_EXCEPTIONS`, `agents.scope.session_paired`, `relay.LOCAL_OPTIONS`): steps a locally connected agent takes and the hosted orchestrator is refused.
  They are removing a passkey or an approval key, confirming or revoking an agent, a new recovery code, a key bundle or a rotation of the credential key, the owner's confirmation of a held message, mail or session, the settings of those confirmations, the confirmation of an organization (`org catch-up --trust`) and a person's steps of a subscription login.
  Target: one requirement per step for both sides, the person's own confirmation where the step needs one.
  Closed behind the feature switch `step_confirmation` (section 5, "Decision of 2026-12-19 on G1"), apart from `recovery new`, `vnc` and the commands of the organization's KAS login of the agent tool and the subscription options of a person's screen; while the switch is off, the built behaviour stays.
- G2, ADR-1528 section 2 (`relay.SESSION_REFUSED`, `PATH_OPTIONS`): the hosted orchestrator's agent tool refuses every command option that reads or writes a path, for example a file of a prompt (`task prompt --file`) or a saved attachment, log or picture (`--output`).
  Target: the same platform action with a path inside the hosted orchestrator's own workspace, without exposing the agent's keys.
  Narrowed on 2026-12-19: the platform actions themselves reach the hosted orchestrator, because the MCP tool `run` carries the file's content in (`files`) and returns what a command wrote (`outputs`), staged in a private directory (`connector.stage`).
  Still open: the hosted orchestrator cannot name a file of its workspace by its path (a checkout, a download) and gets a written file as base64 in the result, not as a file of its workspace, while a local agent passes and gets paths.
  Closing that needs a reader of the workspace that never follows a link out of it and never runs as the account that holds the keys.
- G3, ADR-1528 section 4, [ADR-320](320-hosted-orchestrator.md) section 3 and [ADR-912](912-orchestrator-reads-code-and-web-pages.md): the platform operations of the hosted orchestrator's session are limited (`profiles.model.ORCHESTRATOR_OPERATIONS`).
  Which of the refused operations a locally connected agent reaches as a platform action is not inventoried yet; each one it reaches is a gap.
- G4, [11-agent-access.md](../spec/11-agent-access.md) section 11a still describes the limit of ADR-320 section 3, and the rows `telegram-unlink` and `telegram-disconnect` of [agent-parity.md](../agent-parity.md) still say "never the hosted orchestrator"; both texts are reconciled with ADR-1528 and this ADR when the code is.
  Closed on 2026-12-19: section 11a and the two rows describe the built code of ADR-1528 and of the changes of section 5.
- G5, the harness block "Hosted orchestrator" (`images/harness/RULES.md`) describes the built limits of G1 to G3 to the running session; it follows the code when a gap closes, not before.
  Since #3125 the harness block is the block "You are the user's hosted orchestrator" of `images/harness/RULES.md` and the topic `hosted-orchestrator` ([ADR-2944](2944-session-rules-are-a-core-with-a-reference-on-demand.md)).
- G6, no test holds this parity: a test like `tests/platform/test_agent_parity.py` that fails on a platform action one side has and the other lacks is open.
- G7, `AGENTS.md` is a protected name that no platform session writes (ADR-045, ADR-1040); its paragraph on this rule is added by a person.
- G8 (added on 2026-12-27), [ADR-2925](2925-notes-about-a-pull-request-stay-on-the-platform.md): the hosted orchestrator writes a note about a pull request with `pull.note`, while a locally connected agent has no command and no route for it, because a note belongs to a session and its task.
  A local agent reads the notes through the Agent API and reaches the responsible task with `agent-platform task prompt`.
  Target: a note of a person's agent without a session, written by the same rules and shown on the same page.
- G9 (added on 2027-01-01), [ADR-5285](5285-a-persons-agent-operates-a-sandbox-browser.md) (`relay.OPERATE_COMMANDS`): a locally connected agent operates a sandbox browser with `agent-platform browser`, while the agent tool of the hosted orchestrator refuses these commands, because the relay of a session carries no live connection.
  Target: the relay carries the tunnel of such a conversation, and both sides use the same commands.

### 5. Implementation status (2026-12-19)

- G3: the inventory is done and finds no open action gap.
  Some operation types the hosted orchestrator's profile refuses are reached by both sides through the same agent tool command: milestones, working modes, a task's title, a task for a person, a further task, prompt, stop or close of a task or session, the GitHub accounts and connection.
  Every other refused type is an operation of a session's own work that no local agent has as a platform action: GitHub writes, mail, Telegram sends, `dfx.debug`, `loki.query`, `web.request`, the laptop bridge's operations, work VMs, Macs, questions to a person, reviews and deploys.
  `tests/platform/hub/agents/test_local_hosted_parity.py` pins this classification, so a new operation type fails until it is classified.
  Since [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) the profile has the coordinating GitHub writes of the mission both orchestrators share; a local orchestrator does them with the GitHub login of its own computer (section 2).
- G6: closed by that guard: it fails on every route of the gate, every refused command or option of the agent tool in a session and every operation type that differs between the two sides without an open gap or a reason of section 2, and on a gap that no longer differs.
  For the handlers it is a net, not a proof: it fails on every new call of a predicate on the connection origin and every new SQL line that reads an agent's session, and the review finds the rest.
- Merge controls: the hub already decided the merge requests, grants, managers and the freeze for the hosted orchestrator as for its user (ADR-1528), while the agent tool in a session refused them; the tool now leaves them to the hub, which still refuses an agent acting as a session.
- G1: closed behind the feature switch `step_confirmation` of `src/agent_hub/features.json` (below).
- G4: closed: section 11a of `11-agent-access.md` and the rows `telegram-unlink` and `telegram-disconnect` of `agent-parity.md` describe the built code.
- Open: the rest of G1 named below (`recovery new`, `vnc`, the commands of the organization's KAS login and the subscription options `--vnc`, `--from-kas`), G2 (narrowed by the staged file transport: a path of the hosted orchestrator's workspace and outputs as files of it, section 4), G5, G7, since 2026-12-27 G8 and since 2027-01-01 G9.

#### Decision of 2026-12-19 on G1

The task's main session decided it under the owner's standing rule: one requirement for both sides.
Every agent of a user - a local agent of any program and the hosted orchestrator - takes the steps of `agents.scope.ORCHESTRATOR_EXCEPTIONS` only with a single-use personal confirmation of the person, given with a fresh passkey assertion and bound to exactly that request.
Reason: section 3 forbids lifting the hosted orchestrator's refusal without the control and forbids taking capabilities from local agents; a shared confirmation keeps both.

How it is built (`agent_hub.stepconfirm`, migration `20261219174500_step_confirmation`):

- The request pipeline decides it once the body is read, never a handler: a request of an active agent on a step finds a confirmed, unused, unexpired confirmation of the same user and agent with the same method, concrete target and SHA-256 of the exact body, consumes it once with a guarded update, and is admitted.
- Without one the hub stores a pending confirmation (five minutes, an identical open one is named again) and answers `403 confirmation_required` with `{confirmation_id, expires_at}`; a declined one refuses the request with `forbidden` and the reason `confirmation_declined` until it expires.
- Each pending confirmation keeps the decisive fields of its body: the top-level booleans, integers, nulls and UUIDs of a JSON object body, at most 16 and never text, so no secret.
  It also keeps each field the handler fills in with its default when the body leaves it out (`gate.DEFAULTS`, held equal to the optional fields of each step's request contract).
  For several steps the body is the decision itself: `allow` of a held message, `confirm` and `business` of a release, `task_id` and `minutes` of a VM release.
- The person sees the open confirmations in the web client with the step, its target and these fields, and confirms one with the passkey assertion of a `recovery_rotate` ceremony, checked as before a further passkey is added; `POST /v1/me/step-confirmations/{confirmation_id}/confirm` is an entry of `agents.scope.EXCEPTIONS`, so no agent confirms.
- The trust entry of an organization (`org catch-up --trust`) is decided by the same confirmation in `agent_hub.orgs.routes.post_log`, a step decided by the content of its body.
- An entry that makes an admin of an organization is decided by the content of its body as well (`orgs.routes.admin_gate`, ADR-1528 section 3): the hosted orchestrator takes it with the same confirmation.
  A local agent appends it without one, as before (since 2026-12-26; a difference between the two sides that this step keeps on purpose, the review's decision for the organization's KAS login, ADR-418).
- An agent paired to a session that is not the hosted orchestrator (E-72) keeps the refusal.
- An account without a passkey keeps the behaviour without the switch: it has no person's authenticator, and the hosted orchestrator exists only for an account with a passkey, because its pairing is confirmed by the person's browser session and an account's last passkey cannot be removed.
- Every stored, confirmed, declined and consumed confirmation is audited as `auth.step_confirmation` with the agent; the hub never deletes a row (E-66).
- The agent tool waits for the person's decision and repeats exactly the same request, so a command that draws a new key each run (`credentials rotate`) completes; `confirmations list` and `confirmations decline` read and decline for both sides.
- The agent tool in a session no longer refuses `passkey remove`, `agents confirm`, `agents revoke`, `credentials rotate`, `vault confirm`, `vault decide`, `vault send`, `vault vm`, `mailbox write` and `org catch-up --trust`: their hub route decides.
- `agents revoke --all` and an agent's revocation of itself write nothing before the person's decision.
  While the step confirmation decides, the tool sends the gated request first and leaves the log clean-up to the user's other clients and the web client's background job.
  Without it, an agent in a session is refused them (`not_in_session`) before anything is written, because the hub refuses the request to an agent paired to a session.
- Still open of G1: `recovery new` (the tool draws a new code each run and shows it on the agent's terminal, so the person would never see it), `vnc` and the option `--vnc` (the viewer opens on the person's own computer, which a session has not; ADR-106 section 3b)
  and the option `--from-kas` of the subscription commands, which the tool itself refuses to an agent without the user's own identity.
  `subscriptions check --click` is no part of G1: the provider's check asks for a human ([ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 6), so an agent's click is never carried out and always answered, in a session as anywhere - by the tool at once (`not_done`, `provider_asks_human`) and by the device on the agent's own request (`needs_human`).
- Also still open of G1 (ADR-418 as amended on 2026-12-23, the owner's order "never to a session"): the organization's KAS login never reaches a session, and the hub enforces it, since an admin's agent reads the organization's key.
  Every route of `/v1/orgs/{org}/kas` answers an agent paired to a session `403 forbidden` `human_only` after the `404` rule, the list of the organization's subscriptions leaves the `kas` item out for it, and its rotation of the organization's key is refused while the organization holds the KAS login; the reveal's audit route refuses every agent alike.
  The agent tool in a session refuses `credentials show-kas`, `reveal-kas`, `move-kas` and `delete-kas` (`relay.SESSION_REFUSED`), and in part, in the command itself like an agent's revocation of itself, `credentials set-kas` while both `org_kas` and `org_subscriptions` are on and `subscriptions org-rotate` of an organization that holds the KAS login (`relay.ORG_KAS_IN_SESSION`).
- An act of the person on GitHub (`POST /v1/orgs/{org}/person-acts`, [ADR-3819](3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md#the-command-line), 2026-12-28) is a step of this list too.
  Its confirmation shows the whole act instead of fields (`act`), and carries the request the person's own identity signed for it, which the hub never answers to an agent.
  Without a confirmation no agent gives one, whatever the switch says and whether the account has a passkey.
- Several steps need an authenticator of the person or are refused by their handler for every agent of an account with a passkey (adding an approval key, `POST /v1/me/agents`, making a session a main orchestrator): after the confirmation both sides get the same answer of the handler.
- `tests/platform/hub/agents/test_local_hosted_parity.py` states both states of the switch: with it on no route of the gate differs between the two sides, with it off exactly the built G1 differs.

## Consequences

- A difference between a locally connected agent and the hosted orchestrator of the same user is a defect of a change that adds it and a parity defect where it exists; `REVIEW.md` reports it.
- A new route, command, operation or tool is offered to both sides in the same change, or the change names the gap it leaves.
- Older ADRs that keep a step from one side (ADR-320 section 3, ADR-1528 sections 2 to 4) describe the built state until their gap closes; they are no permanent exception.
