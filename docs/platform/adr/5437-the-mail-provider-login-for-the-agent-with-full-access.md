# ADR-5437: The organization's mail provider login for the agent with full access

Status: Accepted (implements [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, steps D5 and D6, on the base of [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)); amends [ADR-418](418-subscription-mailboxes-from-kas.md), sections "The password and the reveal" and "Never to a session".

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-72](../KONZEPT.md#e-72), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: An admin's agent with full access shows the password of the organization's mail provider login on the proof of its own key, and the admin's hosted orchestrator uses the login like the agent the admin connected.
  The agent of an ordinary session stays barred.

(Numbered after its pull request, `adr/README.md`.)

## The rule

An agent to which its person has given full access can do on the platform what its person can, with exactly its person's rights.
An ordinary session and its subagents keep their limits.
Where the person's own request is the proof today, the agent proves the act with its own key; nobody copies a passkey, imitates a gesture or records the agent's act as the person's.

## Decision

### 1. Showing the password (D5)

1. `POST /v1/orgs/{org}/kas/reveal` stays one route.
   The checks of the person come first and answer the agent what they answer the person: the 404 rule, the admin right read again under the organization's lock, the stored record and its version (`404`, `409 version_conflict`).
2. The person's own identity sends `{record_id, version}` and is answered `{}` as before.
3. An agent with its own identity that sends the same request is answered `{"proof": …}`: the statement of `agent_hub.agents.proof.issue` for the act `kas_reveal`, asked with `Ask.in_org`, so its target is `<org>/<record_id>` and its content the SHA-256 of the canonical `{record_id, version}`.
   Nothing is recorded as shown.
4. The agent signs the statement with its own key and sends the request again with `proof: {proof_id, signature}`.
   The hub verifies it for exactly this organization, record and version (`proof.prove`), uses it up (`proof.act_on`) and writes `credential.reveal` with `proof: agent_key`, the agent in the detail and in `agent_id`, and the person as the actor.
   The person is told with the notification `agent_act` after the commit; telling never holds the act.
5. Only the person's active agent with full access passes (`agents.fullaccess.require_active_full` inside `issue`, `prove` and `act_on`).
   An agent without full access keeps `403 forbidden` `human_only`; the agent of an ordinary session is answered that before any proof; a revoked agent is `401 key_revoked`, also with a statement it got before, which its revocation voided; a proof of another agent is `404 not_found`; a used, replaced or expired proof and one for another record or version is `400 challenge_mismatch`; a person who sends a proof is `400 request_invalid`.
6. The lock order is that of ADR-4880 section 2: the organization's row, then the audit lock, the agent's row and the row of the proof.
7. The tool (`credentials reveal-kas`) signs a statement only when it names exactly what the command built itself: the act, the organization and record it opened, the version, this agent and its person (`agent_platform.ownproof`).
   Anything else is `response_invalid`, and no second request is sent.
   The password is printed only after the request with the proof answered, in the command's answer on standard output alone.

### 2. Using the login from the hosted orchestrator (D6)

1. "Never to a session" is narrowed to the agent of an ordinary session: an agent paired to a platform session that is not its person's hosted orchestrator (`credentials.orgkas.limited`).
   It keeps `403 forbidden` `human_only` on every route of `/v1/orgs/{org}/kas` and on the rotation of an organization that holds the login, and gets no `kas` item in the list of the organization's subscriptions.
2. The hosted orchestrator reads, stores, removes and moves the login, rotates the organization's key while the login is stored, and is listed the `kas` item.
3. Each of its writes asks the one check of ADR-4880 inside its own transaction, once the rows of the act are locked (`orgkas.allow`), so a revocation either came first or waits for the write.
   Its reads are judged by the request gate, like every read of an agent.
4. Its writes are audited with the agent and tell the person (`credential_changed`), as those of the agent a person connected.
5. The tool no longer refuses `credentials show-kas`, `reveal-kas`, `move-kas`, `delete-kas` and `set-kas` in a session: it cannot tell the hosted orchestrator from the agent of another session and must not decide it, so the request reaches the hub, which decides.

### 3. Taking mailboxes over

1. `subscriptions mailbox --from-kas` runs for the person's agent with its own identity like for the person: the tool's own refusal of such an agent (`owner_only`) is removed.
   The hub's routes decide who reads the login, and every write of the run is audited with the agent and tells the person.
2. Inside a session the option stays refused by the tool.
   The command calls the mail provider from the computer the tool runs on, and a session's guest reaches the hub alone; no device reads the organization's login (ADR-418 as amended).
   This part of D6 stays listed in ADR-4749 section 4.

## What does not change

- No plain value reaches the hub: the client opens the record itself, and no audit row, notification or log line holds the password.
- No switch is added; the routes stay behind the existing switches `org_kas` and `org_subscriptions`.
- What a provider demands of a human stays as ADR-4749 section 6 says.

## Tests

- `tests/platform/hub/subscriptions/test_org_kas_full_access.py`: the agent with full access from the statement to the recorded reveal, the hosted orchestrator on every route, and those who do not pass: the agent of an ordinary session, another person's agent, an agent of a member that is no admin, a revoked agent, a replayed or altered proof.
- `tests/platform/tool/test_org_kas.py`: the command signs and prints, signs no other statement, and refuses nothing in a session by itself.
- The parity guard plays `organization_login_shown`, `organization_login` and `organization_key_with_login` as open steps (`tests/platform/hub/agents/route_parity_cases.py`).
