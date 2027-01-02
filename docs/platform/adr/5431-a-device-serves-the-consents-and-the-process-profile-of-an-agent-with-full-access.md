# ADR-5431: A device serves the consents and the process profile of an agent with full access

Status: Accepted (implements [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, D8, D10, D11, D12 and D13, on the base of [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)).
It amends [ADR-100](100-parallel-subscription-logins.md) section 5, [ADR-1892](1892-subscriptions-owned-by-an-organization.md), [ADR-465](465-operator-profiles.md) decision 2 and [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 1.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-91](../KONZEPT.md#e-91), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: Two steps a device kept for the person are open to the person's agent with full access: the consents of a new provider account and the profile of a platform process.
  The device decides it alone, from the log it verified itself, and asks the hub once more before the effect.
  Every other agent is treated as before.

(Numbered after its pull request, `adr/README.md`.)

## The gap

An agent to which its person gave full access can do on the platform what the person can, with exactly the person's rights.
Two device requests still told a person from every agent:

- `claude.login` and `program.login` dropped the consents of a new provider account when an agent had signed the request (D10).
- `process.profile` refused every agent, also the agent of an operator (D11).

Both requests are sealed for the device, so the hub cannot decide them.
The device has to tell an agent with full access from the agent of a session, and it must not take the hub's word for it.

## Decision

### 1. The device proves full access from its own verified log

- A request an agent signed names the person it acts for: the agent's user in the verified log (`Incoming.agent_of`).
- `requests.service.full_agent_of` is the one decision, and both handlers call it through `Flow.full_agent`.
  It passes only when `crypto.log.wraps.require_full_agent` passes (ADR-4880 section 7): the log names the agent as an active agent of this person with the kind of access `full`.
  A log that proves no kind never passes, and neither does the kind `session`.
- The log is that of exactly one organization, which the device names itself:
  - for a request about an organization (`owner` of the sealed body, ADR-1892) the log of that organization;
  - for every other request the log of the person's private organization on this device (`own_org`): private, with the person as its only user.
    Without exactly one such organization nothing is proven and the agent is refused.
- The log of another organization never stands in for it.
  The other verified logs only take an agent away: an agent that any of them shows as removed by its person or superseded is refused.
- The rights are the person's and nothing more: the role `operator` is still read for the person in the verified platform log, and the admin of an organization is still checked as before.

### 2. The device asks the hub once more before the effect

- Right before the capture, and right before the consents are used for the plan of a login, the device asks the hub whether it still serves the request (`Flow.confirm`, ADR-4880 section 8).
- The hub ends the open requests of a revoked agent, so an agent revoked after the device fetched the request is not served.
  Such a request ends `failed` `forbidden`.
- Without an answer of the hub nothing is done either, but nobody was refused: the request ends `failed` `upstream_unreachable`.
  That holds when the hub cannot be reached and when it answers that it serves nobody right now (`RequestClosed.unanswered`).
- A request of the person itself needs no question and gets none.

### 3. Who gains nothing

- The agent of a session, a subagent and an agent whose log proves no kind: refused as before (`consents_ignored`, `forbidden`).
- The agent of another person: its full access counts for its own person alone, and that person's role decides.
- A revoked agent: refused by the log, and by the hub's answer when the log on the device is older.
- An altered or repeated request: the request is signed and sealed as every device request, and the hub stores each once.
- Nobody copies a passkey or imitates a gesture: neither step ever asked for one, and the journal never says the person acted.

### 4. The record and the notice

- The hub's audit row of the device request names the agent and the person, as for every device request.
- The hub tells the person at once of a device request its agent sent, after the commit and without holding the request back (`agent.account_change`, action `device_request`, target the device).
  The hub cannot say more: the consents and the target of a profile are sealed for the device.
- The device's journal names both: `runner.profile capture user=<agent> person=<person> …` and `runner.login consents_by_agent agent=<agent> person=<person>`.
  Neither line holds a consent, a name or a date of birth.

### 5. What a provider asks of a human

- The consents are the account holder's declaration, and the agent passes on only what its person gave (ADR-100 section 5, "Whose consent").
- A check for humans of the provider stays what ADR-4749 section 6 says: this decision opens no click.

### 6. No lead holds back an agent with full access (D13)

This section amends [ADR-2807](2807-both-orchestrators-of-a-user-have-the-same-mission.md) section 1.

- A lead of another orchestrator never held the person back, so it holds back no agent with full access of that person either.
  `orchestration.gate` refuses a write with `led_by_other` only to an orchestrator whose agent has no full access: a named agent whose certificate names the limits of a session.
- The decision is `agents.fullaccess.has_full`, the rule of ADR-4880 read without a lock: the agent signed the request, is active and confirmed, belongs to this person, and neither its row nor its certificate names the limits of a session.
  It is read before the route and again inside the write's own transaction, under the audit lock, as the lead itself is.
  No lock on the agent is needed: the step is no step of the person, and a revoked agent is refused at the signature of its next request.
- A stored start or re-run of a workflow is judged the same way when it is sent (`workflowruns.jobs`).
- The lead stays what the orchestrators coordinate by: `mission lead list` still shows who leads, and the rules of an orchestrator still tell it to leave a led target alone unless its person orders otherwise.
- The person is told of each such write: the notice `agent.account_change`, action `agent_act`, target `led_write:<task>` or `led_write:pull-<number>`.
  The row is written in the write's own transaction, so it exists exactly when the write does, and it is published after the commit, when the answer has gone out.
  A write on a target nobody else leads tells nothing, as before.
- The audit row of the write names the agent and the person, as for every write of an agent.
- `GET /v1/me/orchestration` answers `full_access`, so the tool holds back nothing the hub would let pass: `pr ready`, whose order is sealed, is the one command that asks.
- Nobody else gains: an ordinary session was never an orchestrator and keeps its own limits, another person's leads and agents never meet (a lead belongs to one user), and a request is signed and used once as every request.

### 7. The terminal of a session without a terminal (D8)

- The device request `terminal.attach`, the hub's tunnel and the forced command in the session's VM already serve the person's agent as they serve the person (ADR-544): the requester is verified, its person's right on the task decides between reading and writing, and the hub names that access in the pairing.
  What was missing is a form an agent can use: `window open` needs a terminal of the computer.
- `agent-platform window screen <task> [--session] [--type TEXT|-] [--key KEY]` is that connection with `ssh` on a pseudo terminal of the command.
  It waits until the pane is drawn and stands still, types what the call names, waits again, detaches and answers the rows of the pane as text.
- No part of the hub, the device or the guest changes, and no right is added: a reader sees the screen and a reader's tmux client takes no keys; who may not read the task gets no connection.
  The agent of a session has no command of the group `window` (`relay.SESSION_REFUSED`), and a revoked agent is refused at the signature of its first request.
- The screen is never stored or logged (KONZEPT E-46): it exists in the command until it is printed on standard output, which the caller asked for.
  The text to type is an argument or the standard input of the call and goes into `ssh` alone.
- The person is told as of every device request of its agent (section 4), and while the connection of a writer lasts, a turn typed into the pane is audited with that person as its writer (ADR-544, `terminal.attached`).

### 8. The messages of the linked Telegram account (D12)

- A text of a linked Telegram account is a `prompt` of the task of the person's hosted orchestrator, with the channel in its sealed body (ADR-706 sections 1 and 4).
  The person reads it in the chat of that task and answers there; the orchestrator's answers go to the linked chats.
- An agent with full access reads the same with `agent-platform telegram messages [--limit] [--before]`: the prompts of that task whose body names the channel, each verified and opened with the agent's own key, oldest first.
  It answers as its person does on the platform, with a prompt to the orchestrator, which section 6 no longer holds back.
- Who reads: the hub names the caller as an agent with full access (`GET /v1/me/orchestration`, `full_access`), or the command reads nothing.
  An agent with the rights of a session is refused before the task is asked for, a revoked agent at the signature of its first request, and no request names a user, so the agent of another person reaches only what is its own person's.
- No part of the hub or the device changes and no right is added: the agent's key opens only what its person's log gives it.
  Nothing is stored, and the texts go to the answer of the command alone.
- The read leaves the rows every read of an agent leaves; the prompt the agent answers with is audited with agent and person, and the person is told of it where another orchestrator leads the task (section 6).

### 9. Open work

- D9, acting as support: open.
  A customer's verifiers know a support person by the keys the platform log certifies for the role (ADR-096), and that log names no agent.
  The agent of a support person is admitted once the platform log names the agents of a support person and their removal, so that every verifier of a customer sees both; that is a change of the platform log and of its three verifiers and gets a decision and a pull request of its own.
- D12, a message the agent itself sends to the linked chats, and the delivery of a new message to a local agent without a call: open.
  Both need a request the device that runs the bot serves for the person's agent, in the form of sections 1 and 2.

## Consequences

- The gate and `GET /v1/me/orchestration` read one more row by its primary key, the gate only when another orchestrator leads the target; both stay within the maximum of their endpoints (`tests/platform/hub/orchestration/test_orchestration_timing.py`).
- Every agent paired today has full access unless its certificate says otherwise, so from this state on a lead is a sign between the orchestrators and the hub enforces it only against an agent with the rights of a session.
- The agent tool needs no change for D10 and D11: `agent-platform device profile` and `subscriptions add --consent` already send both requests for an agent, without a prompt on a terminal and without a browser.
- No feature switch and no setting: the behaviour is on wherever this state runs.
- Until certificates that name the kind of access are issued (ADR-4880 section 6), no log proves `full`, and every agent is treated as before.
- No route of the hub changes for D10 and D11.
- A person with two private organizations on one device gets no agent served for their own matters there; the person's own request is not affected.

## Tests

- `tests/platform/runner/requests/test_full_agent.py`: the decision itself, for the person's agent, the agent of a session, an agent without a proven kind, another person's agent, a revoked agent, a request about an organization and a missing or doubled private organization.
- `tests/platform/runner/profiling/test_requests.py`: the operator's agent with full access captures from the request to the checked `done`; every other agent, and an agent the hub no longer serves, starts no capture.
- `tests/platform/runner/login/test_sandbox_units.py`: the consents of an agent with full access reach the plan of the login; those of every other agent are dropped, and a request the hub no longer serves ends `forbidden`.
- `tests/platform/hub/agents/test_actions.py`: the notice of an agent's device request to its person.
- `tests/platform/hub/orchestration/test_gate.py`: an agent with full access writes on what another orchestrator leads, from the signed request to the stored write, and its person is told; an agent with the rights of a session, another person's agent and a revoked agent do not pass.
- `tests/platform/hub/agents/route_parity_cases.py`, case `led_task`: the person and the person's agents leave the same rows on a led task.
- `tests/platform/tool/test_windowscreen.py`: the screen read and the keys typed on a pseudo terminal, from the command to a pane and back; a reader's keys not taken; no connection past a refusal of the hub or the device; the renderer of the screen.
- `tests/platform/tool/test_telegram_messages.py`: an agent with full access reads what the linked account wrote, from the command to the opened prompts; an agent without full access, a revoked agent and a person without an orchestrator read nothing.
- `tests/platform/tool/test_missionclaim.py` and `tests/platform/tool/test_pr_merge.py`: the tool holds back no agent the hub names as one with full access.
