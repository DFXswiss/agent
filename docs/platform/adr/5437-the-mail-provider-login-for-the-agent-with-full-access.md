# ADR-5437: The organization's mail provider login for the agent with full access

Status: Accepted (implements [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) section 4, steps D5, D6 and D7, on the base of [ADR-4880](4880-a-full-access-agent-proves-an-act-with-its-own-key.md)).
Amends [ADR-418](418-subscription-mailboxes-from-kas.md), sections "The password and the reveal" and "Never to a session", and [ADR-101](101-agent-vault.md), decision 5.

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-72](../KONZEPT.md#e-72), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: An admin's agent with full access shows the password of the organization's mail provider login on the proof of its own key, and the admin's hosted orchestrator uses the login like the agent the admin connected.
  A person's agent with full access gives out a value of the person's own vault on the proof of its own key.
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
   An agent without full access keeps `403 forbidden` `human_only`, and the agent of an ordinary session is answered that before any proof.
   A revoked agent is `401 key_revoked`, also with a statement it got before, which its revocation voided.
   A proof of another agent is `404 not_found`; a used, replaced or expired proof and one for another record or version is `400 challenge_mismatch`.
   A person who sends a proof is `400 request_invalid`.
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
2. Inside a session the command runs as [ADR-5505](5505-taking-mailboxes-over-from-inside-a-session.md) decides: a session's guest reaches the hub alone, so a device makes the calls of the mail provider as the sealed device request `kas.call`.
   The hub serves the stored login to no device (ADR-418 as amended); the sender opens it and seals it for the one call.

### 4. Showing a value of the personal vault (D7)

1. A person sees one value of an item of their own personal collection in the web view: the browser opens the item and shows one field on request, and the hub is not asked.
   The agent tool gets the same act: `vault show --id --field [--output FILE]`.
2. Nobody watches an agent, so the hub decides who is shown a value and keeps who was: the new route `POST /v1/vault/items/{id}/reveal` (`agent_hub.vault.reveal`) is asked before the tool gives anything out, with `{version, field}`: the version the tool opened and the name of the field, never its value.
3. Only an item of the caller's own personal collection is known there; every other item, also one the caller reads in a workgroup's or an organization's collection, is `404 not_found`, as the web view shows no value of those.
   Another version than the stored one is `409 version_conflict`.
4. The person's own identity is answered `{}` and nothing is recorded, as in the web view.
5. An agent is answered `{"proof": …}`: the statement of `agent_hub.agents.proof.issue` for the act `vault_reveal`, whose target is the item's ID and whose content is the SHA-256 of the canonical `{field, item_id, version}`.
   It signs the statement with its own key and sends the request again with `proof: {proof_id, signature}`; the hub verifies it for exactly this item, version and field, uses it up and answers `{}`.
6. The act is attributed by the rows of the proof: the audit rows `agent.proof` (`issued`, `signed`, `acted`) name the agent, the person and the act, the row of `hub.agent_proof` the item, and the person is told with the notification `agent_act`, which names the item, after the commit.
   No audit action is added, and no row names a value.
7. Who passes is decided as in section 1, point 5: only the person's active agent with full access; the agent of an ordinary session and an agent without full access are `403 forbidden` `human_only`, a revoked agent `401 key_revoked`, another person's agent `404 not_found`.
8. The tool opens the item, asks the hub, and gives the value out only after the hub answered: in the command's answer on standard output, or with `--output` as the whole content of that file (mode 0600) and then not in the answer.
   It signs a statement only when it names exactly the act, the item, the version, the field, this agent and its person (`agent_platform.ownproof`).
   No request, error, log line or command argument carries a value.
9. In a session the tool sends the request and the hub decides, as in section 2, point 5; `--output` takes only a file staged for the call, like every option that writes a path.

## What does not change

- No plain value reaches the hub: the client opens the record itself, and no audit row, notification or log line holds the password or a value of the vault.
- A session still uses an item through the platform tools without seeing it (ADR-101 decisions 2 to 4); the items of a workgroup's and an organization's collection are shown to nobody, as before.
- No switch is added; the routes of the login stay behind the existing switches `org_kas` and `org_subscriptions`.
- What a provider demands of a human stays as ADR-4749 section 6 says.

## Tests

- `tests/platform/hub/subscriptions/test_org_kas_full_access.py`: the agent with full access from the statement to the recorded reveal, the hosted orchestrator on every route, and those who do not pass: the agent of an ordinary session, another person's agent, an agent of a member that is no admin, a revoked agent, a replayed or altered proof.
- `tests/platform/tool/test_org_kas.py`: the command signs and prints, signs no other statement, and refuses nothing in a session by itself.
- `tests/platform/hub/vault/test_vault_reveal.py`: the agent with full access and the hosted orchestrator from the statement to the answer that lets the value out, the person, and those who do not pass: the agent of an ordinary session, another person's agent, a revoked agent, a replayed or altered proof, a proof for another item, version or field.
- `tests/platform/tool/test_vault_show.py`: the command gives the value out in its answer or in a file alone, signs no other statement, and gives out nothing the hub refused.
- `tests/platform/tool/realhub/test_vault_show_realhub.py`: the agent a person connected, from `vault add` to `vault show` against the served hub, and another person's agent and a revoked agent that get nothing.
- The parity guard plays `organization_login_shown`, `organization_login`, `organization_key_with_login` and `vault_value_shown` as open steps (`tests/platform/hub/agents/route_parity_cases.py`).
