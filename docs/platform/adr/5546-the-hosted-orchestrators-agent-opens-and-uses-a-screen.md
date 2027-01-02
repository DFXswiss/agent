# ADR-5546: The hosted orchestrator's agent with full access opens and uses a screen

Status: Accepted.
It opens step D3 of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4.
Its base is [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md) and [ADR-5429](5429-screens-and-the-laptop-bridge-for-an-agent-with-full-access.md).
It amends [ADR-106](106-vnc-when-a-human-is-needed.md) section 3b, [ADR-320](320-hosted-orchestrator.md) section 3 and [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) section 3.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The hosted orchestrator's agent to which its person gave full access opens a screen, looks at it and acts on it.
  The tunnel of the screen runs through the relay of its session, and the tool itself is the viewer, without a display.
  The request is checked inside its transaction, recorded as the agent's own act and told to the person.

(Numbered after its pull request, `adr/README.md`.)

## Decision

### 1. Who opens a screen

1. An agent paired to a platform session sends the device request `vnc.open` only as the hosted orchestrator of a person who gave it full access.
   `vnc/routes.py` (`screen_asked`) decides it inside the transaction of `POST /v1/device-requests` that stores the request, with `agents/ownact.acted` ([ADR-5429](5429-screens-and-the-laptop-bridge-for-an-agent-with-full-access.md) section 1).
2. The root request is the act `screen_open`, and its target is the request.
   The follow-up `{join: true}` stays the act `screen_key`.
3. The hub writes one audit row `agent.proof` with the step `acted`, the agent and the person it acts for, and publishes the notification `agent.account_change` with the action `agent_act` for the person after the commit.
   A request the hub stored before is decided again and leaves no second row.
4. The agent holds the client end of the tunnel, `GET /v1/vnc/{request}`, of a request it signed itself only with full access, decided again in the transaction that admits the end (`joined_row`).
5. The rights on the target are the person's: the session, the login or the Mac is one the person may open a screen of, and the device is the one that serves it.
6. A revocation ends it: a revoked agent gets `401 key_revoked` for the request and for the tunnel, and the hub closes a tunnel the revoked key holds.

### 2. A WebSocket through the relay of the session

1. In a session the tool has no network of its own, so the tunnel's WebSocket runs through the relay that carries its requests ([05-runner.md](../spec/05-runner.md) section 17.2a).
2. The tool signs the upgrade request `GET /v1/vnc/{request}` with the agent's key, as it signs every request, and asks the guest to open it (`stream.open` on the socket of the claimed orchestrator).
3. The guest journals it as a `hub.relay` record with `upgrade: "websocket"`.
   It does so only while the orchestrator holds the claim, and the record names the session like every relay.
4. The runner admits the record as it admits every relay and opens the WebSocket at its own hub with exactly the tool's headers.
   It opens one only for the tunnel of a screen, `/v1/vnc/<request>`, and at most two at a time for a session.
5. The hub checks the upgrade as it checks the one of a tool outside a session: the agent's signature, the replay protection and the rule of section 1.
   The runner and the guest add no right and cannot sign for the agent.
6. The messages travel in both directions in order: the runner hands the hub's messages to the guest and takes the tool's from it (`POST /v1/relay/{id}/stream/down` and `/stream/up`), and the tool sends and receives them on the orchestrator's socket (`stream.send`, `stream.recv`).
   No message is journaled or logged.
7. The records of a screen stay sealed from end to end: the device seals the tunnel's key to the agent's key, and neither the hub, the runner nor the guest's control process can read or forge a record (`agent_runner.vnc.tunnel`).
8. A stream belongs to the orchestrator that opened it.
   Its name is the id of its relay record, which only the opener learns; the stream calls exist only on the socket of the orchestrator's account, and no other session of the device reaches that socket or the guest.
9. A stream ends when either side closes it, when the tool or the runner stops asking for it, when a side does not keep up, and with the orchestrator.
   Every queue and every message is bounded.

### 3. The viewer without a display

1. `agent-platform vnc (--login | --session | --task | --mac | --join) --output FILE [--key K] [--type TEXT] [--click X,Y[,BUTTON]] [--move X,Y] [--scroll X,Y,DIRECTION] [--pause S]` opens the screen and starts no viewer of a person.
2. The tool is the viewer itself (`agent_platform.vncview`): it authenticates to the device's VNC server with the one-time password, sends the events in the order of the command line, asks for one whole picture and writes it as a PNG file.
3. Each command opens the screen once and closes it; the agent looks at the picture, decides and runs the next command.
4. The result names the size of the screen, the number of events and the file; nothing of the screen is printed or logged.
5. The same command runs for the agent on a computer of the person, which may open a person's viewer instead.
6. In a session the picture is a file of the call: `--output` names a plain file name, and the result carries the file (the staged files of ADR-1750 gap G2).
   The tool opens no path the agent chose.
7. In a session the command needs `--output` or an event: a session has no viewer of a person to start (`invalid_argument`, reason `vnc_view`).

### 4. Unreachable is never a refusal

1. A hub that refuses the tunnel answers with its status, and the tool reports `hub_refused` with that status.
2. A hub, a runner or a relay socket that was not reached, or did not answer in time, is `hub_unreachable`: nobody was refused, and the agent may ask again.
3. A device that did not join the tunnel, or whose screen ended, is `device_request_failed` with `unpaired` or `screen_ended`.
4. A device that does not answer the request in time is the `waiting` step of every device request.

### 5. What stays with the computer of the person

1. `vnc --trace FILE` writes the diagnosis of a person's viewer to a path of that computer; a session runs no viewer of a person and has no such path, so the option is refused there (`not_in_session`).
2. `subscriptions add --vnc` and `subscriptions login --vnc` start a person's viewer by themselves when a login needs a person.
   In a session the same screen is opened with `vnc --login <request> --output <file>`, so the hosted orchestrator takes the same step with its own viewer.

## Who does not gain

- The agent of an ordinary session, a subagent and an agent with the access `session` get `403 forbidden` for the request and for the tunnel.
- A revoked agent gets `401 key_revoked`, also when the revocation arrives while the request runs: the check waits for it and nothing of the request is kept.
- The agent of another person fails where that person would: the target and the device are not its person's, and the request of another person's agent is `not_found` at the tunnel.
- A request that is repeated or altered fails the signature and replay checks of the signed call, which this decision does not touch; the relay passes the tool's headers on unchanged and signs nothing.
- A session that holds no claim opens no stream, and no session attaches to the stream of another.

## Versions

- The guest has the contract change `ADR-5546` (`src/agent_guest/contract_changes/`).
- The runner version rises with the raise `ADR-5546` of the kind `rule`: a runner without it opens no stream, and the tool then reports `hub_unreachable`.
  The hub's minimum does not rise.

## Tests

- `tests/platform/hub/stream/test_vnc_tunnel.py`: the hosted orchestrator opens and uses a screen and joins the one its person opened; the ordinary session, the subagent, another person's agent and the revoked agent do not; the proof row and the notice; a revocation during the request and one that ends an open screen.
- `tests/platform/hub/agents/test_agent_person_parity_routes.py`: the case `screen_open` of the parity table.
- `tests/platform/guest/orchestrator/test_relaystream.py`: the guest's stream, its bounds and ends, the claim it needs, and both sockets.
- `tests/platform/runner/orchestrator/test_stream.py`: the runner opens only the tunnel of a screen, carries both directions in order, answers a refusal with the hub's status and an unreachable hub as that.
- `tests/platform/tool/test_vnc_view.py`: the tool opens a screen through the relay, sends the events in order and writes the picture; what a session may name; refused, unreachable and ended.
- `tests/platform/hub/agents/test_local_hosted_parity.py`: the command `vnc` runs in a session; `--trace` stays with the person's computer.
