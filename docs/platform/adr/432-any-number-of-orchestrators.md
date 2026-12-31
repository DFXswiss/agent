# ADR-432: Any number of orchestrators per person

Status: Accepted (2026-12-02, decision of the owner, [E-63](../KONZEPT.md#e-63)).
Supersedes
[ADR-082](082-agent-own-identity.md) §3 ("Exactly one, also in the logs") and, where they say that a new agent replaces
the previous one, ADR-082 §1 (L5 "the user has no active agent"), §2 (the replacement in the confirmation batches) and
§4 (the replacement by a new pairing as a revocation), [ADR-056](056-delegated-agent-access.md) §4a (one main
orchestrator, `agent_one_per_user`) and [ADR-320](320-hosted-orchestrator.md) §1 ("Exactly one per user"; built in a
second step, §7). §7 superseded by [ADR-763](763-one-hosted-orchestrator-per-user.md) (2026-12-07, decision of the
owner): the orchestrator hosted at `/orchestrator` is exactly one per user and always the same one; §1-§6 and §8-§9
stay.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): the passkey gesture is no longer the only way to confirm a further agent of a person's account; an active agent with full access confirms it with its own signature.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, A1).

- [KONZEPT](../KONZEPT.md): [Idee 34](../KONZEPT.md#k-idee-34), [A3](../KONZEPT.md#a-3), [E-04](../KONZEPT.md#e-04), [E-63](../KONZEPT.md#e-63)
- Deviates from DESIGN.md: no
- Summary: A person has any number of orchestrators at once (local agents on one or more computers and orchestrators on the platform, in any mix); a new one is added next to the others (`alongside` in the membership log) and replaces nobody; an agent ends only by an explicit revocation, so records an agent wrote for the person or the organization stay valid

## Context

The owner, verbatim (task of 2026-12-02): „Es soll beliebig viele Orchestratoen geben" – „Die Einschränkung auf nur
einen orchestrator soll vollständig entfernt werden".

Until now every new pairing replaced the person's previous orchestrator: the hub revoked it (`replaced`) in the
confirming transaction, and in every membership log the `agent_add` of the higher generation removed it at the same
`seq`; every verifier counted an agent of a lower generation as revoked in every log (`wraps.revoked_agents`).
Opening "Orchestrator" in the web pairs the hosted orchestrator (ADR-320 §2), so it replaced the person's local agent
in the background.
Records that agent had written - the company GitHub accounts of the organization with their signing
keys, subscriptions, mailboxes - then had a revoked author: the runner admits as author only an active admin or that
admin's active, not revoked agent (`credentials/identities.py`), so every GitHub operation of the organization failed
until the person paired again and connected each account anew.
The next pairing repeated it.

## Decision

### 1. The membership log: agents added `alongside`
- `agent_add` and the `agent` member of `genesis`/`accept` take an optional member `alongside: true` (exactly `true`;
  any other value is `header_invalid`).
  The signature rules (L4) are unchanged.
  The user may append it; the agent
  itself only above the generation of every agent of the user in that log.
  A certificate of the current form (`v: 2`,
  §9) is valid only with `alongside`.
- **With `alongside`** the agent rule (`log_agent`) asks: the generation differs from the generation of every other
  agent of the user in the log, and it is higher than the generation of every agent of the user that was added
  without `alongside`.
  No other agent is touched; the user has any number of active agents (`OrgState.agents_of`).
- **Without `alongside`** the entry keeps its meaning of ADR-082: the generation is higher than every other agent's
  of the user and every active agent of the user is replaced (removed at the same `seq`, its R owed by the user).
  So
  every existing log verifies exactly as before, and no agent replaced in the past comes back.
- **Revoked agents across logs** (`wraps.revoked_agents`): an agent is revoked when its user, an agent of its user or
  itself removed it in any log, or when an agent of the same user with a higher generation that was added **without**
  `alongside` exists in any log.
  An agent added `alongside` supersedes nobody.
- **An agent that comes back** after it was removed together with its user (the same keys and generation, ADR-082),
  through the user's rejoining or a later `agent_add`, stays marked `alongside` only while its first entry and every
  return are: one first added without `alongside` still supersedes the agents below it although it returns
  `alongside`, one whose entries all are `alongside` supersedes nobody, and a return without `alongside` replaces as in
  ADR-082 and ends the mark for good (`log.json`, `alongside_valid.returning` and `alongside_valid.rejoining`).
- Every rule that named "the active agent" now names each of them: `remove` of a user removes all its agents ("with
  its user"); catch-up gives every slot of a user to each of its active agents (ADR-082 §9.4); the credential readers
  of a user are the user, each active agent that is not revoked and the entitled devices; `rotation.losers` names all
  agents of the subject.
  The R of a removed agent does not shrink because other agents of its user stay: it held the
  keys itself.
- **Explicit confirmation** (`trust {subject}`, ADR-082 §9.1 as amended): any active agent of the user (or the user)
  may confirm the user's membership; the user's `anchors` keep every signer once, in the order of its first `trust`
  (the projection carries them as `anchors`), and after the user's own confirmation nothing changes any more.
  An org
  that a revoked agent joined for the user consents again while **any** signer of `anchors` is the user or an agent
  that is not revoked (`wraps.anchored`): revoking one confirming agent leaves the confirmation of another one
  standing, a later `trust` of a revoked agent withdraws nothing, and an active agent that did not confirm anchors
  nothing.
  `unconfirmed` lists an org once no such signer is left.
  Both rollout gates stay apart: `log.trust` for a
  batch with `trust`, `log.agents_alongside` for one with an agent added `alongside`.
- Implemented in the reference `agent_hub.log` (copied to `agent_runner.crypto.log` by `copy_tool.py`) and in
  `web/src/core/log`; the shared vectors `contracts/vectors/log.json` carry the log `alongside` (several agents of one
  user, the revocation of one of them, the old form still replacing) with its heads, projections, revoked agents and
  credential readers, and the negatives `alongside_*`.

### 2. The hub
- `POST /v1/me/agents` (and the confirmation by the agent of an account without a passkey) revokes no agent any more;
  the unique index `agent_one_per_user` is dropped and the index `agent_user_gen` on `(user_id, gen)` becomes unique
  (migration `0087_agents_alongside`): a generation names one agent of a user.
  `replaces` is no longer written.
- Every new agent entry must be `alongside` (`409 client_outdated` for an `agent_add`, or a `genesis`/`accept` with an
  `agent` member, without it): the hub no longer revokes the other agents, so an entry that would remove them from a
  log while the hub keeps them active is refused.
- **Rollout gate.**
  Runners announce `log.agents_alongside`.
  The hub refuses a batch that adds an agent `alongside`
  while an active device of the organization has not announced it, and a batch that adds a device (other than by its
  own `accept`) to an organization whose log holds such an entry (`409 peer_outdated` with the devices), the rule of
  `log.support` (ADR-096).
  A release-44 runner would stop at the unknown member; with the gate it never sees one.
- The reason `replaced` remains for exactly one flow: the recovery of an account without a passkey with its recovery
  code (ADR-071 §3) installs the recovering agent and revokes the others - the code takes the account over from a lost
  computer, and that is what its holder asked for.

### 3. The clients
- The web client, the agent tool (`agent_add` of a delegation and of its own addition, the `agent` member of
  `genesis`/`accept`) and the hosted orchestrator's pairing write `alongside: true`.
- An agent adds itself to every log of its user in which **it** is missing (`selfadd`), no longer only where the user
  has no agent, as long as its generation is above that of every agent of its user in that log; below a newer
  sibling the tool leaves the log alone and the user's client (the web job "agents") adds it.
- No client asks or warns any more that a pairing replaces another orchestrator.

### 4. Revocation only explicitly
An agent ends only by: "Disconnect" in the settings, `agents revoke`, the end of the session of an orchestrator on the
platform (`session_ended`, ADR-082 §6.6, unchanged by ADR-320 §4), an unclaimed pairing (`unclaimed`) and the
recovery of §2.
Neither `pair` nor `register` nor opening "Orchestrator" revokes another agent.
The revocation of one
agent removes only that agent from the logs (with its R) and rotates the user's `CK` (ADR-082 §9.5): the user's other
agents stay readers and receive the new epochs like every other reader.

### 5. Records stay valid
Nothing has to be re-signed when another orchestrator is added: the author of a record (a company GitHub account with
its signing key, a subscription, a mailbox, a credential record, a wrap, an event) stays an active, not revoked agent
of its user.
Places that assumed "the one active agent" and now take every active agent: the runner's author check of
company accounts (`identities._author_key` through `revoked_agents`), the tool's author check (`Account.author_key`
over all agents of the user), catch-up and the credential readers (the hand-over of keys), the hub's attribution and
audit ("Agent of <user>" names the agent that acted, each with its own `agent_id`), notices to the user (they go to the
user's channel, which every agent of the user reads) and the deliveries to an orchestrator session (by its session,
not by "the" orchestrator).
The re-sign of ADR-082 §9.5 runs only after an explicit revocation, as before.

### 6. What stays
- **Own keys and certificate per agent.**
  Every agent draws its own key pair; the person's certificate names exactly
  that agent, its keys and its generation; no agent ever holds another agent's key.
- **Approval.**
  A local agent is confirmed with the passkey gesture of the pairing-tagged login (ADR-056 §4a); the
  hosted orchestrator keeps the approval of ADR-320 §2.
  An agent still cannot confirm a pairing of a person's account.
- **Scope.**
  The hosted orchestrator's scope (`agents/scope.ORCHESTRATION_WRITES`, the built-in profile
  `orchestrator`) is unchanged.
- **Revocation is complete for the one agent.**
  A revoked agent's key is refused at once, it is removed from every log
  with the rotation of everything it read, and `CK` is rotated: it can sign nothing valid any more, and none of this
  touches the user's other agents.

### 7. Several hosted orchestrators
**Superseded by [ADR-763](763-one-hosted-orchestrator-per-user.md) (2026-12-07):** the owner decided that there is
exactly one hosted orchestrator per user at `/orchestrator`, always the same one; the hub refuses a second one
(`409 orchestrator_unavailable`, reason `exists`), the page opens the one instead of a list, and closing it ends its
session while the task stays the user's hosted orchestrator.
The table and the migration below stay; the text is kept
as the record of what was built.

"Orchestrator" in the web lists the person's orchestrators on the platform (create a new one, open, close) instead of
opening exactly one; the hosted orchestrators are kept by task, not by user.
Built in a second step after
§1-§6, which end the outages; built as follows:

- **Hub.**
  `hub.hosted_orchestrator_task` has one row per task (primary key `task_id`, an index on `user_id`;
  migration `0088_hosted_orchestrator_tasks`) and a `number`: at the creation, under the user's lock, the smallest
  number that no open hosted orchestrator of the user holds (a closed one's number is free again; each existing row is
  copied with the number 1).
  The migration is additive: the table of 0053 (`hub.hosted_orchestrator`, one row per
  user) stays and the hub keeps it naming the user's newest hosted orchestrator, so the previous hub code runs on the
  new schema during a rollout (one open hosted orchestrator per user, as before).
  The hub reads both tables; a row only
  the previous code wrote is listed with the number it will get and is taken over at the user's next creation.
  While
  both releases run, the previous code knows only the newest one of a user (profile lock, pairing without the extra
  gesture and the pause rule apply on its instances to that one); a later migration may drop the old table once no
  hub of the previous release runs, and copies the rows that were not taken over yet first.
  `POST /v1/tasks` with
  `orchestrator: true` keeps its checks (the user's private organization, never captured, an analysis or local; the
  creations of one user are serialised by the user's lock) but
  no longer refuses a second one: `409 id_conflict` for an open one goes, every creation adds a row.
  The profile lock,
  the pairing without the extra gesture and the pause rule work per task as before.
- **`GET /v1/me/orchestrator`** keeps its route and read audit and adds `orchestrators`: every hosted orchestrator of
  the user whose task is not closed, newest first (at most 100; a longer list adds `truncated: true`), each with its
  number, its task, its newest main session (state, device) and that session's newest orchestrator agent (state,
  `last_used_at`).
  `orchestrator` stays and names the first of the list, so a web client of the previous release,
  which reads only that member, still opens the newest open one (or creates one more when there is none).
  Additive: no
  new route, no new read action.
- **Closing one is closing its task** (`POST /v1/tasks/{task}/close`, the task's normal close): its session ends and
  its agent is revoked (`session_ended`, §4); the user's other hosted orchestrators, their sessions and agents stay as
  they are.
  The closed task keeps its row (its profile stays fixed) and leaves the list.
- **Web.**
  "Orchestrator" shows the list (the default name from the number - "Orchestrator", "Orchestrator 2", ... -
  the sealed title where it differs, state, device, created; a hint when the list was cut; the last use of each one's
  agent stands only in the settings list "Connected agents", ADR-642) with "New orchestrator",
  "Open" and "Close" per entry; opening the page reads the list and does nothing else.
  "New orchestrator" creates one
  more, with the numbered default name as its sealed title (the number the hub will give it, read from the list just
  before: titles are end-to-end encrypted and the hub never reads them, so the hub decides the number and the list
  names the entry by it), and runs the start of ADR-320 §1 for it; "Open" runs the same start for that one task (a
  session that ended gets the first prompt again, a session without an active agent is approved) and then opens it;
  "Close" asks first and closes only that task.
  Nothing is created, paired or revoked without the person's click.

### 8. Threat model (changes to `11-agent-access.md` §9)
- "Agent pairs an agent of its own, or two orchestrators at once": two at once is now allowed; what limits pairing is
  unchanged (the passkey gesture of a person, an agent never confirms a pairing of a person's account).
  A stolen agent
  key no longer gives a way to *replace* the person's orchestrators, only to add more under the same conditions as
  before; the list shows every agent with its kind, computer and last use, with "Disconnect" per entry.
- "Stolen agent key": a new pairing no longer revokes the stolen key by itself.
  The person revokes it explicitly
  (settings, `agents revoke`, "Disconnect all agents"); the runbook says so.
  An agent may revoke the other agents of
  its user (§4), so a stolen agent key can also disconnect the person's other orchestrators; the person sees it in the
  agent list and the notification and pairs again.
- "Revoked agent": the hub's refusal of its key (`key_revoked`) is the first line.
  Independent of the hub, every log
  verifier guarantees two rules: a certificate issued since this decision (`v: 2`, §9) is valid only in an entry that
  adds its agent `alongside`, so no agent paired since then can replace other agents in a log; and an agent adds
  itself to a log only above the generation of every agent of its user there (§3), so an agent removed in one log
  cannot add itself to another log of its user that already holds a newer agent.
  An older agent missing in such a log
  is added by the user's client, which leaves out every agent the logs or the hub revoke.
- New row: a revoked agent and its records.
  Its author signatures stop verifying everywhere (`revoked_agents`), the
  records it wrote last are `unverifiable` until another agent or the person writes them again, and the web and the
  tool name the record, the reason and the one step that repairs it.
- "Stolen agent key of an account without a passkey": `agents confirm` adds further orchestrators and replaces none.
  Several agents may hold the account's identity; revoking one ends its access at the hub but does not take back its
  copy of the identity.
  The remedy is the recovery with the code (§2) and, once it exists, the rotation of the
  identity.
- New row: an orchestrator of the person may close a task of a hosted orchestrator of the same person (closing a task
  is an orchestration write); the end of its session revokes that orchestrator's agent (`session_ended`).
  The audit
  names the acting agent; the person sees it in the task and agent lists and opens a new one.
- The surface grows with the number of active agents (each one is a full delegation of the person).
  There is no upper
  limit on their number (the owner's order); every pairing still needs the person.
  Visibility and the per-agent
  revocation are the counter, as for one agent.

### 9. The certificate form of this decision
Every certificate issued from now on carries `v: 2` in its text (`P || "agent-cert\0" || canonical({agent, gen, pub,
user, v})`; the web client, the agent tool's delegation and the hosted orchestrator's pairing sign it).
A `v: 2`
certificate is valid in a membership log only in an entry with `alongside: true`; a `v: 1` certificate (the form of
ADR-082) stays valid in both forms of the entry, so every existing log verifies unchanged.
The hub accepts only `v: 2`
for a new pairing (`POST /v1/me/agents`, the conversion of ADR-082 §5).
Outside the logs (the agent's own anchor, the
hub's list) both forms name the same agent and verify.
An entry the agent writes itself (`agent_add` with `by ==
subject`, or the `agent` member of `genesis`/`accept`) with `alongside` needs a generation above that of every agent of
its user in that log; `append_batch` refuses an agent entry without `alongside` for every caller.
The shared vectors
carry both forms and the negatives (`alongside_current_cert_*`, `alongside_self_add_below_sibling`,
`alongside_removed_agent_self_adds_in_other_log`).

## Consequences
- The outage of 2026-12-02 cannot recur through a pairing: a new orchestrator never revokes the author of an
  organization's records.
- Existing agents, logs and records stay as they are; nothing is migrated in the logs.
  The first `alongside` entry of
  an organization needs every active device of it on a runner that announces `log.agents_alongside`
  (`409 peer_outdated` names the others).
- An agent tool of an earlier release refuses a log that holds an `alongside` entry (`header_invalid`), and the hub
  refuses its agent entries without `alongside` (`409 client_outdated`), until it is updated to this release, as with
  the entries of ADR-079 and ADR-471.
- The open draft "Records of a replaced agent stay usable after re-pairing" loses its cause: its re-sign of the
  records of a *replaced* agent and its refusal of a silent re-pairing (`already_paired`) are no longer needed; its
  stricter readers and "unverifiable is never usable" remain useful on their own.
