# ADR-112: The orchestrator mode – a session that only monitors and instructs, enforced as a rights profile

Status: Accepted (2026-11-30)

Implements [E-48](../KONZEPT.md#e-48) (a session in the orchestrator mode never works itself; it monitors other
sessions, reads their status, progress and results and instructs them; everything else is blocked technically, a
prompt alone is not enough). Builds on [Idee 34](../KONZEPT.md#k-idee-34) (the delegated main orchestrator),
[§10](../KONZEPT.md#k-10) (the harness, [Punkt 5](../KONZEPT.md#k-10-b5): hooks block forbidden actions before they
run, the sandbox enforces them as well; [Punkt 7](../KONZEPT.md#k-10-b7): formal checks), the rights profiles of
[ADR-094](094-rights-profiles-and-agent-roles.md) and the sessions of [ADR-088](088-full-subagents-and-limits-as-settings.md).
Keeps [E-11](../KONZEPT.md#e-11): the mode is a restriction a person chooses, never a default.

## Context
- A session has two kinds of means: the **agent's own tools** (Claude Code's `Read`, `Glob`, `Grep`, `Edit`, `Write`,
  `WebSearch`, `AskUserQuestion`; the platform MCP tools; for the main orchestrator of Idee 34 the tools of its agent
  tool, `mcp__orchestrator__*`) and **operations** (`request_operation`, checked by guest, runner and hub). The work VM
  and browser tools reach the runner as `workvm.call`; the read tools as `platform.query`.
- A rights profile (ADR-094) already restricts operation types (hub H2b, runner pre-check, guest local refusal), the
  work VM and browser tools (runner, and the guest does not offer them) and the reach of reads. It cannot take away
  the file tools, `WebSearch` or the agent tool's tools, and its snapshot binds every session below it: a session
  restricted to delegation could only start children restricted the same way, so nobody would do the work.
- A session's guest learns its profile only at a start of the agent; a resume on the session's own VM did not even
  send it (the amenders ran only for a moved session), so the guest forgot it.
- PR #273 (working modes, ADR-098 step 1) is not merged. The mode is therefore built as its own mechanism that a
  working mode can later take over unchanged (§7), not stacked on #273.

## Decision

### 1. The orchestrator mode is the built-in rights profile `orchestrator`
- Classes `{delegate}`: the operation types `subagent.request`, `subagent.instruct` and `subagent.stop` (and every
  later type of that class), reach `all` (it reads like its human, ADR-089). Derived from the classes like every role
  (`agent_hub/profiles/model.py`, `contracts/ops/classes.json`).
- What the session may do is exactly what E-48 allows: **monitor and read** with the platform read tools
  (`get_context`, `list_tasks`, `get_task`, `get_task_messages`, `get_subagent_result`, `get_operation`,
  `list_operations`, `get_notifications`, `get_whiteboard`, `list_workgroups`, `list_members`, `get_usage`,
  `list_audit`, `list_workgroup_operations`, `get_metrics`) and **instruct** with `request_operation` of the three
  delegate types. Everything else is refused, every operation type of the classes `read` (the GitHub reads are work on
  a repository, among them reviewing a pull request), `write`, `run`, `ask`, `scan`, `review` and `merge`, and every
  tool of §3.
- "Other sessions" are the sessions it starts and instructs: its subagents (ADR-088, full sessions that keep running).
  Monitoring reaches every session and task the session may read. Instructing a session of another task would need a
  signed prompt of a person ([E-43](../KONZEPT.md#e-43), ADR-083) and is not part of this decision.
- **Ways to choose** (all existing, nothing new): a writer sets the task's profile to `orchestrator` on the task page
  or with `agent-platform task profile --task ID --profile orchestrator` (`PUT /v1/tasks/{task}/agent-profile`); a
  session starts a child in the mode with `subagent.request` `profile: "orchestrator"`. A task that should start in
  the mode is captured first ([E-41](../KONZEPT.md#e-41)), given the profile and then started; a running task can be
  switched at any time (§3).

### 2. The mode binds only its own session
- An `orchestrator` snapshot binds the session it belongs to, and the task's snapshot only the task's main sessions.
  A child's effective profile leaves out every orchestrator snapshot of its ancestors and of its task
  (`agent_hub.profiles.store.effective`, the runner's `state.effective` walk). What a session may give a child is
  `delegable(session)` – its effective profile without orchestrator snapshots, exactly the effective profile of a child
  started without a profile; a child started with a profile must lie within it (hub H2b, runner pre-check).
- So the orchestrator delegates the work to children that may do what its task owner may (A1 for them), or a narrower
  role it names (`development`, `review`, …); every other restriction of the chain keeps binding them.
- A built-in name always wins over an own profile stored before the role existed (`store.definitions`), so a
  workgroup's old profile named `orchestrator` never gets this behaviour.

### 3. Enforced on the harness level, three times
- **Guest – the agent's tools** (`agent_guest/profiles.py`): `disallowed_tools` of the mode is every tool but the
  platform read tools and `request_operation`: the file tools, `WebSearch`, `AskUserQuestion`, `mcp__orchestrator__*`
  and the work VM and browser tools. They are not offered (`--disallowedTools`), and the **PreToolUse hook denies
  them** before any other rule (rule 0, reason `tool_withheld`, journaled and audited as rule 2,
  `control_routes/hooks.py`). This holds for every profile: a tool a profile withholds is now denied by the hook, not
  only left out of the offer. The harness names the mode (section "Orchestrator mode" of `RULES.md`, brief in
  `harness.py`), but nothing depends on the model following it.
- **Guest – operations**: `request_operation` of another type is refused locally (`rights_denied`, ADR-094 §3).
- **Runner**: the pre-check refuses every other type and `workvm.call` (no `workvm.request`); a session of the mode
  starts or resumes only on a guest from 0.14.0 (`guest_features.ORCHESTRATOR`), else it fails `hook_unavailable`;
  the profile amender runs for every start of the agent, also a resume on its own VM (`RequestAmender.on_resume`).
- **Hub**: H2b refuses every other type (`denied`, `rights_denied`), bindingly.
- **A change takes effect at once.** After every stored section `agent_profiles` the runner sends each running
  session whose effective profile changed its new profile (`PUT /v1/sessions/{id}/profile`, guest 0.14.0,
  `agent_runner/profiles/live.py`); from the next tool call the hook withholds what it withholds. A running session of
  the mode on an older guest is ended `hook_unavailable`. The offer of the tools (`--disallowedTools`) and the harness
  brief follow at the next start of the agent; the hook already denies, so nothing waits for them.
- Every blocked attempt is recorded (`hook.denied`, the operation rows `denied`/`rejected`), [§10 Punkt 8](../KONZEPT.md#k-10-b8).

### 4. Rollout
- The runner announces `agent.orchestrator`. The hub refuses to assign the profile `orchestrator` to a task while an
  active device of the organization has not announced it (`409 peer_outdated`) and denies a `subagent.request` with the
  child profile `orchestrator` from such a device (`rights_denied`): an older runner would neither pass the mode by for
  the children nor keep it in the guest. `MAX_FEATURES` of the hub rises from 16 to 32 (a 17th token would have dropped
  the last one in sorted order).
- Guest 0.14.0 (contracts: `guest/session-profile.*`, the deny reason `tool_withheld`); a VM of an older golden runs no
  session of the mode (§3).

### 5. Web and agent tool
- The task page shows the profile and, for `orchestrator`, what the mode blocks; the choice is the existing profile
  select (the hub lists the built-in role). The session tree names a child's own role, never its parent's orchestrator
  (`sessionRole`, `web/src/core/profiles/profiles.ts`).
- `agent-platform task profile --task ID --profile orchestrator` (search words "orchestrator", "überwachen",
  "delegieren"); `profile list` shows the role.

### 6. What this replaces
- [ADR-094](094-rights-profiles-and-agent-roles.md) §1 "Effective rights of a session = the intersection of the
  task's snapshot and every snapshot along its chain of parents" and "A child never has more than its parent": not for
  the profile `orchestrator`, whose snapshot binds only its own session (§2). A child still never has more than its
  parent may delegate.
- [ADR-094](094-rights-profiles-and-agent-roles.md) §2 "A tool is allowed when its class is allowed by the profile's
  types … the read tools are `read`": for the mode, the agent's own tools are withheld as well (§3).
- Interpretation [A1](../KONZEPT.md#a-1) (subagents may do the same as their main agent): a main agent in the mode may
  do less than its subagents (E-48 is the owner's newer rule).
- `RULES.md` "What you may do" (read and write files in the workspace): not in the mode; its section says so.
- [ADR-098](098-working-modes.md) §1 "Modes … never narrow what the task's own sessions may do": the orchestrator mode
  of E-48 narrows; see §7 for the transfer.

### 7. Transfer into a working mode
When the working modes of ADR-098 exist, the mode is carried over without a second mechanism: the catalogue entry
`orchestrator` names the profile `orchestrator` as the rights of the task's main sessions (switching the mode on sets
the task's profile, switching it off clears it) and its brief is the section "Orchestrator mode" of `RULES.md`; the
planning, packages and helpers ADR-098 lists for that mode run in the subagents the orchestrator starts. Enforcement
stays §3.

## Consequences
- A person can run one session that only coordinates: every tool and operation outside monitoring and instructing is
  refused by guest, runner and hub, also when the mode is switched on while the session runs.
- Its subagents do the work with the task owner's rights or a named role; the separation of ADR-094 §6 applies to them
  as before.
- A resumed session's guest keeps its profile (it lost it before).

## Alternatives considered
- **A prompt or harness rule only**: explicitly not enough (E-48).
- **A flag on the session beside the profile**: a second mechanism for the same job (restricting a session); the
  profile already reaches hub, runner and guest.
- **Stacking on PR #273 (working modes)**: excluded by the order, the mode would wait for an unmerged change; §7 keeps
  the transfer simple.
- **Suspending the session to apply a changed profile**: works only between turns; the live profile applies at the
  next tool call.

## Deviation from DESIGN.md
None beyond ADR-001.
