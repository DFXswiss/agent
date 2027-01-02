# ADR-5431: A device serves the consents and the process profile of an agent with full access

Status: Accepted (implements [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, D10 and D11, on the base of [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)).
It amends [ADR-100](100-parallel-subscription-logins.md) section 5, [ADR-1892](1892-subscriptions-owned-by-an-organization.md) and [ADR-465](465-operator-profiles.md) decision 2.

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

## Consequences

- The agent tool needs no change: `agent-platform device profile` and `subscriptions add --consent` already send both requests for an agent, without a prompt on a terminal and without a browser.
- No feature switch and no setting: the behaviour is on wherever this state runs.
- Until certificates that name the kind of access are issued (ADR-4880 section 6), no log proves `full`, and every agent is treated as before.
- No route of the hub changes, so no response time changes.
- A person with two private organizations on one device gets no agent served for their own matters there; the person's own request is not affected.

## Tests

- `tests/platform/runner/requests/test_full_agent.py`: the decision itself, for the person's agent, the agent of a session, an agent without a proven kind, another person's agent, a revoked agent, a request about an organization and a missing or doubled private organization.
- `tests/platform/runner/profiling/test_requests.py`: the operator's agent with full access captures from the request to the checked `done`; every other agent, and an agent the hub no longer serves, starts no capture.
- `tests/platform/runner/login/test_sandbox_units.py`: the consents of an agent with full access reach the plan of the login; those of every other agent are dropped, and a request the hub no longer serves ends `forbidden`.
- `tests/platform/hub/agents/test_actions.py`: the notice of an agent's device request to its person.
