# ADR-5429: Screens and the laptop bridge for an agent with full access

Status: Accepted (opens steps of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4 on the base of [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)); amends [ADR-106](106-vnc-when-a-human-is-needed.md) sections 3 and 3b and [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) section 4.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The agent to which its person gave full access takes the pass to a screen, joins a screen its person opened, and switches and releases the laptop bridge from the hosted orchestrator.
  Each act is checked inside its transaction, recorded as the agent's own act and told to the person.
  A bridge keeps serving on a computer of the person only.

(Numbered after its pull request, `adr/README.md`.)

## The gap

A person who opened a screen in the web can hand it on with a one-time pass and can watch it from a second place.
Its agent with full access could do neither: the pass was the web session's alone, and the key of a screen reached only the one who asked for it.
The hosted orchestrator of a person could neither switch the laptop bridge nor release it to a workgroup, although its person can do both.

## Decision

### 1. One check, one record, one notice

1. `agents/ownact.acted(connection, principal, act, target, now)` runs inside the transaction of the act, after the rows of the act are locked (lock order of ADR-4880 section 2).
2. It calls `fullaccess.require_active_full`: an agent without full access gets `403 forbidden`, a revoked one `401 key_revoked`, and nothing of the act is kept.
3. It writes one audit row `agent.proof` with the step `acted`, the agent, the act and its target.
   The row names the person the agent acts for and, as `agent_id`, the agent; its proof is `agent_key`, so no record says that the person made a gesture.
4. It returns the notification `agent.account_change` with the action `agent_act` for the person, which the route publishes after the commit and which never holds the act back.
5. The acts are `screen_pass`, `screen_key`, `screen_join`, `host_switch` and `host_release`.

### 2. The pass to a screen (formerly D1)

1. `POST /v1/vnc/{request}/passes` answers the person's agent with full access on a request the person signed.
   The route leaves the list of routes an agent never reaches (`agents/scope.py`).
2. The pass is the same one the web gets: one use, bound to the request, and it ends with the request.
3. The tool command is `agent-platform vnc --pass REQUEST`.
   It prints the pass to standard output and writes it nowhere else.

### 3. Joining a screen the person opened (formerly D2)

1. The agent sends a follow-up `vnc.open` with the body `{join: true}` to the person's request.
   The hub stores it only after the check of point 1 (`screen_key`).
2. The device answers only on a request a person signed, and only to the person's own agent.
   It confirms the follow-up and answers `{step: "vnc", key, password, idle_seconds}`, sealed to the agent's key, or `failed` with `forbidden`.
   Neither answer ends the request.
   A hub the device cannot reach for that confirmation is no refusal: the device gives no key, answers `failed` with `upstream_error` and logs `join_unanswered`.
3. The agent holds the client end of the tunnel, `GET /v1/vnc/{request}`, after the check of point 1 (`screen_join`).
4. The tool command is `agent-platform vnc --join REQUEST`, which bridges the screen to a local port like the command that opens one.
5. A screen of an organization's device and a request an agent signed stay as they are.

### 4. The switch and the release of the laptop bridge (part of D4)

1. `PUT /v1/me/host` and `PUT /v1/workgroups/{wg}/host` answer the person's hosted orchestrator after the check of point 1 (`host_switch`, `host_release`).
   The agent on the person's computer writes as before and leaves no proof row: it acts with the person's identity.
2. In the session of the hosted orchestrator the tool runs `host on`, `host off`, `host release` and `host status`.
   `host on` and `host off` there change the hub's switch only, as the person's tool on another computer does for a bridge that runs elsewhere; nothing is served, marked or closed in the guest.

### 5. The two kinds of agent

1. **The agent on a computer of the person** does everything of screens and the bridge there as the person does, with the tool's commands and without a question on a terminal or in a browser.
   It opens a screen (`agent-platform vnc`, ADR-106 section 3b), serves the bridge (`host on`) and sets that computer's gate (`host confirm`, `allow`, `revoke`).
   Nothing of this was kept from it; the tests of section "Tests" show each.
2. **The hosted orchestrator** has the same rights and no computer of the person.
   Where the bridge serves and where its gate lies is a fact outside the platform's decision ([ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 6).
   A command that arrives over a bridge runs in the account that serves it, so a bridge served in a session's guest would reach the guest and not the person's computer.
   Every act on the bridge the hub holds is open to it (point 4).
3. **Opening a screen from the hosted orchestrator (D3)** is not built here and stays listed in ADR-4749 section 4.
   It lacks no right but a way: the relay of a session carries single requests and no WebSocket, and the guest has no viewer.
   Until both exist the agent could ask for a screen and not use it, which opens nothing.
   The screens it needs for its own work it reaches without VNC today: the platform browser of a session by its operations, and the check of a login with `subscriptions check --relay`.

## Who does not gain

- A session, a subagent and an agent with the access `session` get `403 forbidden` at the check of point 1.
- A revoked agent gets `401 key_revoked`, also when the revocation arrives while the act runs: the check waits for it and the act is rolled back.
- The agent of another person fails where that person would: the request, the workgroup and the switch are not its person's.
- A request that is repeated or altered fails the signature and replay checks of the signed call, which this decision does not touch.

## Tests

- `tests/platform/hub/stream/test_vnc_tunnel.py`: the pass and the join end to end, the refusals, the proof rows and the notices.
- `tests/platform/runner/vnc/test_requests.py`: the device answers the join of the person's agent and refuses every other follow-up.
- `tests/platform/tool/test_vnc.py`: `vnc --join` and `vnc --pass`.
- `tests/platform/hub/agents/test_bridge_of_the_hosted_orchestrator.py`: the switch and the release, the refusals, and a revocation during the act.
- `tests/platform/tool/test_hostbridge_in_session.py`: the commands in the session of the hosted orchestrator.
- The agent on the person's computer: `tests/platform/tool/test_vnc.py` opens and bridges a screen; `tests/platform/tool/test_hostbridge.py` serves the bridge (`test_the_bridge_serves_until_it_is_switched_off`, `test_an_allowed_command_is_answered_sealed`) and sets the gate (`test_the_commands`, `test_the_gate_decides_on_the_laptop`).
- `tests/platform/hub/agents/route_parity_table.py`: the rows of the steps that stay.
