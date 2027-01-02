# ADR-5576: The hosted orchestrator sets the gate of its person's laptop

Status: Accepted (opens the gate of step D4 of [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4 on the base of ADR-4880, ADR-5429 and [ADR-5552](5552-the-hosted-orchestrator-serves-the-bridge-of-its-own-computer.md)); amends [ADR-904](904-hosted-session-with-the-owners-full-capabilities.md) section 4.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: The hosted orchestrator of a person sets the gate of the bridge on the person's laptop with an order it signs with its own key.
  The laptop verifies the order itself, bounds what it sets and names the agent in every entry.
  The person's own settings stay as they are, and the person may keep the gate to that computer alone.

(Numbered after its pull request, `adr/README.md`.)

## The gap

A person sets the gate of the bridge on the laptop: the question before each operation, and standing permissions per task and category for a limited time.
The agent on that laptop sets it there as the person does.
The hosted orchestrator has the person's rights and runs elsewhere, and its session refused the three commands of the gate.

## The rule that holds

1. What a person can do, the person's agent with full access can do through the platform, and the platform is never stricter for that agent than for the person (ADR-4749).
2. So the protection level of the person's own laptop, which the person sets, is open to that agent: it changes it with its own signature under full access.
3. Every such change is recorded as the agent's own act and names agent and person in the audit, and the person is told at once, after the commit.
4. The agent's key under full access stands for the person there.
   Revoking the agent ends it at once: the hub takes no further order, and the laptop removes what that agent set before its next request runs.
5. A session without full access, a revoked agent, another user and a request that is repeated or altered gain nothing.

## Decision

### 1. The order

1. In the session of the hosted orchestrator, `host confirm on|off`, `host allow` and `host revoke` build an order `{id, user, agent, action, state?, task?, category?, minutes?}` (`agent_platform.hostorder`).
2. The agent signs it with its own key as its own act (`act_text` of ADR-4880: the act `host_gate`, the order's ID as the target, the SHA-256 of the order as the content, the person, the agent and an end 15 minutes later).
3. The tool hands it to the hub with `PUT /v1/me/host` and the field `gate` instead of `enabled`.
   The command answers with the order and the hub's view of whether a bridge of the person polls.

### 2. The hub

1. The hub takes an order only from the person's hosted orchestrator, and only one that names this agent and this person.
   The agent on a computer of the person sets that computer's gate there and is answered `403 forbidden` with `gate_on_this_computer`; the agent of every other session keeps `personal_agent_only`.
2. The act is decided inside the transaction (`agents/ownact.acted`, act `host_gate`, the target the order): one audit row `agent.proof` that names the person and, as `agent_id`, the agent, and the notification `agent.account_change` for the person, published after the commit.
3. The order waits in the hub's memory, at most 16 per person and 15 minutes each, and leaves with the next poll of the bridge on a computer of the person (`gate` in the answer of `POST /v1/me/host/poll`).
4. The hub sets nothing on the laptop and stores no order.

### 3. The laptop

1. With every answer of a poll, before the request of that answer, the bridge judges the agents the gate's entries and the orders name.
   An agent counts when the hub lists it as active and the laptop itself verifies the person's certificate that names the agent, its keys and full access, with the person's key the laptop holds.
2. An order is applied when such an agent signed it for this person, it has not ended, and the laptop has not seen it before.
   Any other order changes nothing.
3. **Bounds, set on the laptop whatever the order says:**
   - an agent's `confirm off` is an entry `{agent, granted, until}` that ends after 480 minutes at the latest; its `confirm on` ends it;
   - a standing permission ends after 480 minutes at the latest, as the person's does;
   - every entry names the agent that set it, also the entries the agent on the laptop sets;
   - the refusal lists of the gate hold for every operation as before.
4. **The person's own settings:** the person's `confirm off` has no end and no order changes it.
5. **The revocation:** an entry counts only while its agent counts (point 1).
   When an agent no longer counts, the bridge removes exactly the entries of that agent, before the next request runs.
   While the hub cannot be asked, nothing is removed and no entry of an agent elsewhere counts: the laptop asks the person.
6. **On this computer only:** `host local on` is the person's choice that the gate is changed on this computer only; then no order is taken.
   It is off by default, and the command runs only on that computer.

## Who does not gain

- The agent of an ordinary session and a subagent: the hub refuses the order, and the laptop accepts no signature of an agent whose certificate does not name full access.
- Another person's agent: the hub passes its order to its own person only, and the laptop accepts only agents its own person certified.
- A revoked agent: `401 key_revoked` at the hub, also when the revocation arrives while the act runs; the laptop no longer counts it and removes its entries.
- An order that was altered, has ended, names another person or is handed over again changes nothing.
- The hub: it passes orders on and can end what an agent set; it cannot make an order or an agent of its own count.

## Tests

- `tests/platform/tool/test_hostorder.py`: from the command in the session to the laptop's gate; the end after 480 minutes; the person's own setting; the entries with their agent; the reset of exactly one agent's entries; everybody who does not pass; the setting of this computer only; a hub that cannot be asked.
- `tests/platform/hub/agents/test_bridge_of_the_hosted_orchestrator.py`: the order at the hub with its proof row and notice, the refusals, a revocation during the act.
- `tests/platform/tool/test_hostbridge.py`: the gate on the laptop as before.
