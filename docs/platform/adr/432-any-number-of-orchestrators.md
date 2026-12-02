# ADR-432: Any number of orchestrators per person

Status: Accepted (2026-12-02, decision of the owner, [E-51](../KONZEPT.md#e-51)). Supersedes
[ADR-082](082-agent-own-identity.md) §3 ("Exactly one, also in the logs") and, where they say that a new agent replaces
the previous one, ADR-082 §1 (L5 "the user has no active agent"), §2 (the replacement in the confirmation batches) and
§4 (the replacement by a new pairing as a revocation), [ADR-056](056-delegated-agent-access.md) §4a (one main
orchestrator, `agent_one_per_user`) and [ADR-320](320-hosted-orchestrator.md) §1 ("Exactly one per user"; built in a
second step, §7).

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [A3](../KONZEPT.md#a-3), [E-04](../KONZEPT.md#e-04), [E-51](../KONZEPT.md#e-51)
- Deviates from DESIGN.md: no
- Summary: A person has any number of orchestrators at once (local agents on one or more computers and orchestrators on the platform, in any mix); a new one is added next to the others (`alongside` in the membership log) and replaces nobody; an agent ends only by an explicit revocation, so records an agent wrote for the person or the organization stay valid

## Context

The owner, verbatim (task of 2026-12-02): „Es soll beliebig viele Orchestratoen geben" – „Die Einschränkung auf nur
einen orchestrator soll vollständig entfernt werden".

Until now every new pairing replaced the person's previous orchestrator: the hub revoked it (`replaced`) in the
confirming transaction, and in every membership log the `agent_add` of the higher generation removed it at the same
`seq`; every verifier counted an agent of a lower generation as revoked in every log (`wraps.revoked_agents`).
Opening "Orchestrator" in the web pairs the hosted orchestrator (ADR-320 §2), so it replaced the person's local agent
in the background. Records that agent had written - the company GitHub accounts of the organization with their signing
keys, subscriptions, mailboxes - then had a revoked author: the runner admits as author only an active admin or that
admin's active, not revoked agent (`credentials/identities.py`), so every GitHub operation of the organization failed
until the person paired again and connected each account anew. The next pairing repeated it.

## Decision

### 1. The membership log: agents added `alongside`
- `agent_add` and the `agent` member of `genesis`/`accept` take an optional member `alongside: true` (exactly `true`;
  any other value is `header_invalid`). The certificate, the signature rules (L4) and who may append it (the user or
  the agent itself) are unchanged.
- **With `alongside`** the agent rule (`log_agent`) asks: the generation differs from the generation of every other
  agent of the user in the log, and it is higher than the generation of every agent of the user that was added
  without `alongside`. No other agent is touched; the user has any number of active agents (`OrgState.agents_of`).
- **Without `alongside`** the entry keeps its meaning of ADR-082: the generation is higher than every other agent's
  of the user and every active agent of the user is replaced (removed at the same `seq`, its R owed by the user). So
  every existing log verifies exactly as before, and no agent replaced in the past comes back.
- **Revoked agents across logs** (`wraps.revoked_agents`): an agent is revoked when its user, an agent of its user or
  itself removed it in any log, or when an agent of the same user with a higher generation that was added **without**
  `alongside` exists in any log. An agent added `alongside` supersedes nobody.
- Every rule that named "the active agent" now names each of them: `remove` of a user removes all its agents ("with
  its user"); catch-up gives every slot of a user to each of its active agents (ADR-082 §9.4); the credential readers
  of a user are the user, each active agent that is not revoked and the entitled devices; `rotation.losers` names all
  agents of the subject. The R of a removed agent does not shrink because other agents of its user stay: it held the
  keys itself.
- Implemented in the reference `agent_hub.log` (copied to `agent_runner.crypto.log` by `copy_tool.py`) and in
  `web/src/core/log`; the shared vectors `contracts/vectors/log.json` carry the log `alongside` (several agents of one
  user, the revocation of one of them, the old form still replacing) with its heads, projections, revoked agents and
  credential readers, and the negatives `alongside_*`.

### 2. The hub
- `POST /v1/me/agents` (and the confirmation by the agent of an account without a passkey) revokes no agent any more;
  the unique index `agent_one_per_user` is dropped (migration `0064_agents_alongside`). `replaces` is no longer
  written.
- Every new agent entry must be `alongside` (`409 client_outdated` for an `agent_add`, or a `genesis`/`accept` with an
  `agent` member, without it): the hub no longer revokes the other agents, so an entry that would remove them from a
  log while the hub keeps them active is refused.
- **Rollout gate.** Runners announce `log.agents_alongside`. The hub refuses a batch that adds an agent `alongside`
  while an active device of the organization has not announced it, and a batch that adds a device (other than by its
  own `accept`) to an organization whose log holds such an entry (`409 peer_outdated` with the devices), the rule of
  `log.support` (ADR-096). A release-44 runner would stop at the unknown member; with the gate it never sees one.
- The reason `replaced` remains for exactly one flow: the recovery of an account without a passkey with its recovery
  code (ADR-071 §3) installs the recovering agent and revokes the others - the code takes the account over from a lost
  computer, and that is what its holder asked for.

### 3. The clients
- The web client, the agent tool (`agent_add` of a delegation and of its own addition, the `agent` member of
  `genesis`/`accept`) and the hosted orchestrator's pairing write `alongside: true`.
- An agent adds itself to every log of its user in which **it** is missing (`selfadd`), no longer only where the user
  has no agent.
- No client asks or warns any more that a pairing replaces another orchestrator.

### 4. Revocation only explicitly
An agent ends only by: "Disconnect" in the settings, `agents revoke`, the end of the session of an orchestrator on the
platform (`session_ended`, ADR-082 §6.6, unchanged by ADR-320 §4), an unclaimed pairing (`unclaimed`) and the
recovery of §2. Neither `pair` nor `register` nor opening "Orchestrator" revokes another agent. The revocation of one
agent removes only that agent from the logs (with its R) and rotates the user's `CK` (ADR-082 §9.5): the user's other
agents stay readers and receive the new epochs like every other reader.

### 5. Records stay valid
Nothing has to be re-signed when another orchestrator is added: the author of a record (a company GitHub account with
its signing key, a subscription, a mailbox, a credential record, a wrap, an event) stays an active, not revoked agent
of its user. Places that assumed "the one active agent" and now take every active agent: the runner's author check of
company accounts (`identities._author_key` through `revoked_agents`), the tool's author check (`Account.author_key`
over all agents of the user), catch-up and the credential readers (the hand-over of keys), the hub's attribution and
audit ("Agent of <user>" names the agent that acted, each with its own `agent_id`), notices to the user (they go to the
user's channel, which every agent of the user reads) and the deliveries to an orchestrator session (by its session,
not by "the" orchestrator). The re-sign of ADR-082 §9.5 runs only after an explicit revocation, as before.

### 6. What stays
- **Own keys and certificate per agent.** Every agent draws its own key pair; the person's certificate names exactly
  that agent, its keys and its generation; no agent ever holds another agent's key.
- **Approval.** A local agent is confirmed with the passkey gesture of the pairing-tagged login (ADR-056 §4a); the
  hosted orchestrator keeps the approval of ADR-320 §2. An agent still cannot confirm a pairing of a person's account.
- **Scope.** The hosted orchestrator's scope (`agents/scope.ORCHESTRATION_WRITES`, the built-in profile
  `orchestrator`) is unchanged.
- **Revocation is complete for the one agent.** A revoked agent's key is refused at once, it is removed from every log
  with the rotation of everything it read, and `CK` is rotated: it can sign nothing valid any more, and none of this
  touches the user's other agents.

### 7. Several hosted orchestrators
"Orchestrator" in the web lists the person's orchestrators on the platform (create a new one, open, close) instead of
opening exactly one; `hub.hosted_orchestrator` is keyed by the task, not by the user. Built in a second step after
§1-§6, which end the outages; built as follows:

- **Hub.** `hub.hosted_orchestrator` has one row per task (primary key `task_id`, an index on `user_id`; migration
  `0065_hosted_orchestrators`) and a `number`: at the creation, under the user's lock, the smallest number that no
  open hosted orchestrator of the user holds (a closed one's number is free again; existing rows are numbered per user
  in the order of their creation). `POST /v1/tasks` with `orchestrator: true` keeps its checks (the user's private
  organization, never captured, an analysis or local; the creations of one user are serialised by the user's lock) but
  no longer refuses a second one: `409 id_conflict` for an open one goes, every creation adds a row. The profile lock,
  the pairing without the extra gesture and the pause rule work per task as before.
- **`GET /v1/me/orchestrator`** keeps its route and read audit and adds `orchestrators`: every hosted orchestrator of
  the user whose task is not closed, newest first (at most 100; a longer list adds `truncated: true`), each with its
  number, its task, its newest main session (state, device) and that session's newest orchestrator agent (state,
  `last_used_at`). `orchestrator` stays and names the first of the list, so a web client of the previous release,
  which reads only that member, still opens the newest open one (or creates one more when there is none). Additive: no
  new route, no new read action.
- **Closing one is closing its task** (`POST /v1/tasks/{task}/close`, the task's normal close): its session ends and
  its agent is revoked (`session_ended`, §4); the user's other hosted orchestrators, their sessions and agents stay as
  they are. The closed task keeps its row (its profile stays fixed) and leaves the list.
- **Web.** "Orchestrator" shows the list (the default name from the number - "Orchestrator", "Orchestrator 2", ... -
  the sealed title where it differs, state, device, last use; a hint when the list was cut) with "New orchestrator",
  "Open" and "Close" per entry; opening the page reads the list and does nothing else. "New orchestrator" creates one
  more, with the numbered default name as its sealed title (the number the hub will give it, read from the list just
  before: titles are end-to-end encrypted and the hub never reads them, so the hub decides the number and the list
  names the entry by it), and runs the start of ADR-320 §1 for it; "Open" runs the same start for that one task (a
  session that ended gets the first prompt again, a session without an active agent is approved) and then opens it;
  "Close" asks first and closes only that task. Nothing is created, paired or revoked without the person's click.

### 8. Threat model (changes to `11-agent-access.md` §9)
- "Agent pairs an agent of its own, or two orchestrators at once": two at once is now allowed; what limits pairing is
  unchanged (the passkey gesture of a person, an agent never confirms a pairing of a person's account). A stolen agent
  key no longer gives a way to *replace* the person's orchestrators, only to add more under the same conditions as
  before; the list shows every agent with its kind, computer and last use, with "Disconnect" per entry.
- "Stolen agent key": a new pairing no longer revokes the stolen key by itself. The person revokes it explicitly
  (settings, `agents revoke`, "Disconnect all agents"); the runbook says so.
- New row: a revoked agent and its records. Its author signatures stop verifying everywhere (`revoked_agents`), the
  records it wrote last are `unverifiable` until another agent or the person writes them again, and the web and the
  tool name the record, the reason and the one step that repairs it.
- The surface grows with the number of active agents (each one is a full delegation of the person). Visibility and
  the per-agent revocation are the counter, as for one agent.

## Consequences
- The outage of 2026-12-02 cannot recur through a pairing: a new orchestrator never revokes the author of an
  organization's records.
- Existing agents, logs and records stay as they are; nothing is migrated in the logs. The first `alongside` entry of
  an organization needs every active device of it on a runner that announces `log.agents_alongside`
  (`409 peer_outdated` names the others).
- The open draft "Records of a replaced agent stay usable after re-pairing" loses its cause: its re-sign of the
  records of a *replaced* agent and its refusal of a silent re-pairing (`already_paired`) are no longer needed; its
  stricter readers and "unverifiable is never usable" remain useful on their own.
