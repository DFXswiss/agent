# ADR-101: Agent vault – a vault of agent.dfx.swiss only for agents: they use secrets without seeing them

Status: Proposed (2026-11-26, DOC-11; concept only – **not commissioned**: nothing is built until the owner decides,
[E-38](../KONZEPT.md#e-38)); **stage 1 and the SSH forwarding of stage 2 commissioned by [E-74](../KONZEPT.md#e-74) (2026-12-10)** as stage S1 of
[ADR-904](904-hosted-session-with-the-owners-full-capabilities.md); decision 1 amended by ADR-904 decision 2 (personal
collections sealed under the user's credential key `CK`), decision 2 and its rejected alternative "Secrets as files in
work VMs" amended by ADR-904 decision 3 (masked environment and per-item plain values in a work VM, per item, off by
default, at most one task and 8 hours, audited, only in workgroups without another writer).
Target of [ADR-538](538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), 2026-12-03): for sessions on runner devices of the platform, "the execution device" that puts a secret in place and runs the tools that use an item (decision 2, Consequences) is the central executor, never a runner device (§4); devices of an organization are part of open decision D-538-1 (§6).

- [KONZEPT](../KONZEPT.md): [E-38](../KONZEPT.md#e-38), [E-37](../KONZEPT.md#e-37), [E-33](../KONZEPT.md#e-33), [E-32](../KONZEPT.md#e-32)
- Deviates from DESIGN.md: no
- Summary: Agent vault (Proposed, not commissioned): a vault of agent.dfx.swiss only for agents, separate from the operator's staff vault; agents use secrets by reference through platform tools (browser sign-in, mailbox, web requests, SSH forwarding, one-time codes, masked test environment) and never see them; plain text only by explicit permission per item; policies, audit without content, revocation at once

Concept for [E-38](../KONZEPT.md#e-38). Builds on [E-37](../KONZEPT.md#e-37) (what the platform can do itself is a
platform tool; a session never holds the secret it names), [E-33](../KONZEPT.md#e-33) (parallel, each operation in its
own sandbox) and [E-32](../KONZEPT.md#e-32) (a working mode is never forced and never on by default).

## Context
Agents need accesses all the time: mailboxes, API keys, logins of web services, SSH keys, second factors. Today such
secrets reach a task as plain text in its prompt – on 2026-11-26 five mailbox passwords for the registration of new
subscriptions went into task prompts, readable by everyone who reads the task, kept in the chat and in the session.
The platform already seals credentials of a user (Claude subscriptions, API keys, GitHub tokens, one mailbox) under the
user's credential key, but only for its own purposes; there is no place where an organization keeps arbitrary secrets
for its agents, and no way for an agent to use one without holding it.

The operator also runs an internal password manager for its staff (a Vaultwarden behind passkey sign-in). That one is
for people and stays internal; agent.dfx.swiss gets its own vault, separate in data, keys and operation.

## Decision (proposed)
1. **Items and collections.** An item holds one secret of a kind: login (address, user, password, sign-in URL),
   API key or token, mailbox (IMAP/SMTP), SSH key, TOTP seed, certificate, secure note. Items live in collections of an
   organization or a workgroup, with name, purpose, owner, tags and an optional expiry. Sealed end to end under the
   keys of the existing key model (the collection's scope key); the hub stores ciphertext and metadata it needs for
   routing only.
2. **Use without seeing (the default).** A task refers to an item by name or ID; platform tools put the secret in place
   on the execution device, never in the session, the chat, a log or the audit:
   - platform browser: "sign in with item X" fills the login form in the browser sandbox;
   - mailbox: "newest mail from Y in item Z" (the tool of E-37);
   - web requests: a request with the item's key as header; secrets in the answer are masked;
   - SSH and Git: the key is forwarded into the work VM as an agent connection, never as a file;
   - second factor: the session receives only the current one-time code, never the seed;
   - tests and builds: secrets as environment of a test VM, masked in every output.
3. **Plain text only by explicit permission.** Per item a person may allow that a session reads the plain value
   (for software that cannot be driven otherwise); off by default, limited in time, audited.
4. **Who may use what.** Per item a policy names the workgroups, tasks, working modes and tools that may use it. A
   request outside the policy is refused with a visible reason; an agent may ask for an item it lacks – the owner
   approves with the passkey (E-05 initiates, never decides).
5. **People.** A vault view on agent.dfx.swiss: add, share with workgroups, edit, rotate, revoke; passkey-protected
   like every write; parity in the agent tool and MCP (E-04) without any plain value in their output.
6. **Audit and alarms.** Every use is a row of the audit (who, which item, which tool, when, result) without content;
   unusual use (new tool, new device, burst) raises a notification. Revocation takes effect at once on every device.
7. **Separate from the internal vault.** No synchronisation with the operator's staff vault; an item moves only when a
   person copies it by hand.

## Stages (when commissioned)
1. Items, collections, sharing, audit, web and tool; use without seeing for mailbox, browser sign-in, web requests and
   test VMs.
2. One-time codes, SSH forwarding, requests by agents with approval, rotation reminders.
3. Short-lived credentials where providers offer them (GitHub app tokens, cloud roles) and automatic rotation.

## Consequences
- Prompts and chats never need secrets again; the mailbox tool of KOR-74 and the per-subscription mailbox of KOR-73
  become the first item kinds when this is built.
- Every tool that uses an item is a platform operation with a class (ADR-094) and runs on the execution device.

## Stage 1 as built (S1a, ADR-904)

ADR-904 (hosted session with the owner's full capabilities, rule E-74, decided 2026-12-10) commissions this vault for
its stage S1 and changes decision 1 with its decision 2: besides the collections of an organization or workgroup there
are **personal collections**, sealed under the owner's credential key `CK` like the owner's credential records, which
only the owner can open. Stage S1a builds the foundation; nothing of it uses an item yet.

- **Items and collections (decision 1).** A vault item record (`04-crypto.md` §4.4a, `agent_hub.crypto.vault` with
  its runner copy): the credential record's form with `scope`/`scope_id` - `cred` and the owner (personal), `wg` or
  `org` and that scope - sealed under the collection's current key epoch (`CK`, `WK`, `OK`) and signed by its author.
  A reader accepts as author of a personal item the owner or the owner's own agents, never a device (04-crypto.md
  §4.4a); of a workgroup's or organization's item a writer of it in the state of the verified log in which the
  collection's epoch was the record's epoch, so an item stays readable after its author lost the right or a new
  pairing replaced the agent that wrote it.
  Kinds: `login`, `api_key` (an API key or token), `mailbox`, `ssh_key`, `totp`, `certificate`, `secure_note`; the
  body `{name, purpose?, tags?, fields}` (`contracts/vault/<kind>.json`). The hub keeps the row in `hub.vault_item`
  (hub migration `20261210225037_vault_items`): the record as sent and only the routing metadata (collection, kind,
  version, epoch, expiry, policy, revocation; ADR-003). Who reads and writes is who holds the key: the owner for a
  personal collection, readers and writers of a workgroup, members and admins of an organization (`agent_hub.vault`).
- **Who may use what (decision 4).** Per item a policy: the workgroups whose tasks may use it, the tasks (or every
  task of those workgroups) and the tools (or every tool of `browser`, `mail`, `web_request`, `ssh`, `totp`,
  `test_env`, `work_env`). A workgroup's item is usable in its workgroup by default, every other item nowhere until
  its policy names workgroups. A personal item is released only to workgroups of the owner's private organization
  (private, created by the owner, no other user a member: `agents.hosted.in_private_org`, the check of the hosted
  orchestrator) in which the owner is the only member with write access and that has no active write release to support (ADR-096, which makes
  the support people writers), never to a workgroup of a team organization, and serves only the
  owner's own tasks there - the release of a personal capability of rule E-72 point 1B as ADR-904 decision 13 decides
  it (`agent_hub.vault.store.owner_only`, `403 forbidden` at the release).
  The hub decides every use (`POST /v1/device/vault/items/{id}/use`, rule E-76, right `device:session`). Which device
  asks follows rule E-62 (the Target line above, ADR-538 §4, ADR-904 section 3): for a session on a platform device
  only a valid central executor (named in a valid central certificate, `central.store.is_executor`) assigned to the
  session's workgroup - the shape of `tasks.completion._central_session` -, never the runner device the session runs
  on (`403 forbidden`); for a session on a device of an organization, the recorded exception of ADR-538 §6 until open
  decision D-538-1, only that device (`contexts.store.own_session`). The session must not have ended, and the item
  is asked for the session's task; the device gets the sealed record only when it holds the collection's key
  (otherwise the item is not found) and nothing refuses it (`revoked`, `expired`, `workgroup`, `task`, `tool`,
  `owner`), with the reason visible. For a personal item the hub checks decision 13 again at each use (`owner`): any
  other member of the organization added after the release, a further writer of the workgroup or a write release to
  support ends its use there. Working modes are not part of the policy (ADR-904 decision 11 (a): no new mode).
- **Audit and revocation (decision 6).** `vault.put`, `vault.policy`, `vault.revoke` and `vault.use` (with the tool,
  the task, the session and, for a refusal, its reason) carry no content. A revocation is a mark that takes effect at once for
  every device, which asks the hub at each use; the hub never deletes an item (rule E-66), and every change keeps the
  old values without the ciphertext in `row_history`.
- **People (decision 5), agent tool part.** `agent-platform vault list|add|rotate|revoke|policy` (11-agent-access.md
  §8.4): fields only from stdin, never printed; `list` opens and checks every item and shows name, purpose, tags and
  metadata. No step asks for a confirmation; every confirmation of ADR-904 stays an optional setting of the owner
  (rule E-11). After a rotation of the owner's `CK` the agent tool seals every personal item again under the new
  epoch (`credentials rotate`, `vault.reseal_personal`, `vault_resealed`); the hub takes it as `version + 1`. A
  personal item a replaced agent of the owner wrote is re-signed by the actor in the same step, also under the
  newest epoch (ADR-082 §9.14, "never orphan"); `vault list` names it `author_not_writer` with the repair.

Not built in S1a (later pull requests of ADR-904 stage S1): the use without seeing (web requests, browser sign-in,
mailbox, one-time codes), the masked environment of test and work VMs and the per-item plain value (decisions 2 and 3,
ADR-904 question 3), SSH forwarding (brought forward from stage 2), the vault view of the web client with its test
vectors of the record (decision 5), notifications on unusual use (decision 6), requests for items by agents. Open:
the web client's rotation of `CK` (job 5, `jobs/credential-rewrap.ts`) does not yet seal the personal vault items
again - it has no vault record code before that view; until it does, the agent tool's next `credentials rotate` -
also when nothing is owed and no agent was replaced (`credkey._rotate`, `vault_resealed`, also 0) - or its next
rotation re-seals what the browser's rotation left under the older epoch.

## Stage 1 as built (S1b, ADR-904): web requests without seeing the secret

The first tool of decision 2: the operation `web.request` (class `write`, ADR-094; 03-api.md section 9, 05-runner.md
section 12.3b, `agent_runner.vaultuse`). A session names an item by its ID and the request; it never gets the secret.

- **Where it runs (rule E-62).** The device that executes the operation asks the hub for the item at each use
  (`POST /v1/device/vault/items/{id}/use`, tool `web_request`, audited as `vault.use`), opens it in memory, puts the
  secret in place and sends the request itself - never the session, the chat or a work VM. The hub answers the record
  only to the device rule E-62 names: for a session on a platform device the central executor that serves its
  workgroup, for a session on a device of an organization that device (ADR-538 section 6). `web.request` is one of the
  credential types the hub routes to a central executor (`central.store.needs_credential`), like `mail.find` and
  `dfx.debug`. Until a central executor takes such operations (ADR-538 steps P2 and P4), a session on a platform device
  is executed by its runner device as every credential operation is today; the hub refuses that device the item, so the
  operation fails `rights_denied` with that sentence and nothing is sent. On a device of an organization it works now.
- **Which items, where they go.** Kinds `api_key` and `login`. The owner fixes where the secret goes, in the item's
  fields (`contracts/vault/api_key.json` gains `query` and `prefix`): an `api_key` in the header its `header` field
  names (with its `prefix`, default `Bearer ` for `Authorization`) and/or in the query parameter its `query` field
  names, `Authorization: Bearer` when it names neither; a `login` as basic authentication. A session never names the
  header or parameter and may at most choose among the places the owner named - so it cannot put a key into a data
  parameter that the endpoint would publish or echo in a form the masking misses. An item goes only to the origin
  (scheme, host, port) its `url` field names; an item without `url` is never sent - so no session can send a key to a
  host of its own choice. Every address the host resolves to must be public (no loopback, private, link-local,
  metadata, NAT64, 6to4 or IPv4-compatible address), the connection goes to the checked address with the host as TLS
  server name, a redirect is not followed, no environment proxy is used, and the body is asked for and read as stored
  (`Accept-Encoding: identity`), so the read bound counts the bytes received.
- **The answer.** Status, at most 50 headers and the body (UTF-8 text, at most 1 MiB read, at most 200 KiB returned),
  every occurrence of the secret - as it is, URL-encoded, Base64 (also `username:password`) and JSON-escaped -
  replaced by `[hidden]` before anything is cut, with the count of the replacements. The bounds are answer bounds
  (`tests/platform/fixed_limits.json`), no count of things people create (A5).
- **Refusals with their reason (E-05).** The hub's reasons (`revoked`, `expired`, `workgroup`, `task`, `tool`, `owner`)
  each with the owner's remedy; a device that may not ask; an unknown item or one whose collection key the device does
  not hold; an item that does not verify (author not a writer, signature, epoch, fields); a kind or place that does not
  fit; another origin. A failure without an answer is retried only for `GET` and `HEAD`.
- **Audit without content (decision 6).** Besides the hub's `vault.use`, each attempt after the item opened is
  `vault.web_request` (the item as target; scope, method, host, status, bytes read, outcome) - never the secret, a
  header, the path, the query or the body.
- **Not in S1b.** The item is named by its ID only: its name is sealed and the hub cannot match it (ADR-003); a name
  needs a listing of the items a session may use, which a later step adds. No dedicated MCP tool: sessions use
  `request_operation` like `loki.query`. The environment of work VMs, a plain value in a VM, SSH forwarding and the web
  view stay later steps of stage S1.

## Stage 1 as built (S1c, ADR-904): vault items in work and test VMs

ADR-904 decision 3 amends decision 2 above (and E-37 and E-08's "no credentials in the work VM") for the items the owner
names: an item may reach a work VM job or a test run as a **masked environment variable** or, for a command-line tool
that reads only a credential file, as **the plain value in a file** - per item, off by default, for one task and at
most 8 hours, audited, and only in a workgroup without a writer but the owner. The rejected alternative below stays
rejected for every other item.

- **The owner's release (decision 3).** `PUT /v1/vault/items/{id}/vm` (03-api.md section 4.8; `agent_hub.vault.store.
  set_vm`, hub migration `20261211035859_vault_vm_release`): a writer of the item's collection who owns the task
  releases the item into the VMs of exactly that task for 1 to 480 minutes (default 480), or ends the release
  (`task_id` null); a new release replaces the old one, so an item serves at most one task. Only for a task of a
  workgroup where the caller is the only member with write access and no write release to support exists
  (`store.vm_writer`): for a workgroup's or organization's item in any organization, also a team organization
  (`sole_writer`); for a personal item only in a workgroup of the owner's private organization (`owner_only`, decision
  13 of ADR-904) - `403 forbidden` otherwise, `404` for an unknown task,
  `409 conflict` (`revoked`) for a revoked item. No confirmation step (E-11). Audited as `vault.vm` (`released`,
  `minutes`, the task) without content; the old values stay in `row_history`. The agent tool: `agent-platform vault vm
  --id --task [--minutes] | --off`; `vault list` shows the release.
- **Which tool, which check.** Three tools of the policy: `work_env` (a `workvm_exec` job's environment), `test_env` (a
  test run's environment) and `vm_file` (a file in either). The hub refuses each of them at every use unless the item
  has a release that names the session's task, has not ended and was set by the task's owner, and the task's workgroup
  still meets the writer rule of the release (reason `vm`, after the reasons of S1a). A further writer, a support write
  release or the end of the 8 hours ends the use at once; a job that started keeps what it got until it ends.
- **How a session names them.** A parameter, after the pattern of `env`: `workvm_exec` and `test.run` take `vault` =
  1 to 16 items `{item, name, as}` (`contracts/common.json#/$defs/vault_vm_items`): `as` `env` (default) puts the value
  into the variable `name`, `file` writes it into a file whose path is in `name`. Kinds and the value placed: `api_key`
  its key, `login` its password, `secure_note` its text (for a credential file such as a cloud provider's key file);
  the hub refuses every other kind for a VM tool (reason `kind`, `store.VM_KINDS`; the device decides no kind) - an SSH key is forwarded in S1d, never placed, and a one-time-code
  seed never leaves the hub. The formal checks (names distinct and not also in `env`) come before any VM is used; a
  `workvm_exec` with `target: "mac"` is refused (`params_invalid`): a dedicated Mac has no helper that masks.
- **Where and how it is placed.** The job helper of the VM (`workvm-job`, helper version 6, 13-work-vm.md section 5)
  gets the items in the job spec on its standard input, writes them into a tmpfs (`/run/workvm-vault/<job>`, 0700,
  files 0600) and never into the job's directory; the supervisor reads and removes the secrets before the command
  starts and removes the files when the command ends (a later `start` sweeps what a lost supervisor left; a reboot
  empties the tmpfs; a `start` whose unit cannot be started removes them at once). A VM of an older work image is
  refused (`unavailable`, nothing is placed); a test run in such a VM ends `error` with its own reason `vault_helper`
  and the sentence as its tail.
- **Masking (decision 3).** The supervisor masks every value in the job's output before it is written - as it is,
  Base64, URL-encoded and JSON-escaped, also across reads (a held tail) - so the answers of `workvm_exec` and
  `workvm_output`, the `workvm.run` records, the run log and the test-run log never hold it. The masking guards against
  a value printed by accident; the command runs as root and can always read or transform its own environment and files
  - which is why decision 3 allows this only in a workgroup without another writer.
- **Where the value travels (rule E-62, ADR-538).** The item is opened through the use route of S1a: the device asks
  `POST /v1/device/vault/items/{id}/use` with the tool at each job and the hub decides (rule E-76). The work and test
  VMs have no boot key before package P7 of ADR-538, so nothing can be sealed to them. The hub answers the item only to
  the device rule E-62 names: **for a session on a platform device the use is refused** (the central executor, not
  the runner, would open it, and it has no sealed path into a VM yet); it becomes possible when the central executor
  seals items to the VM's boot key (P7). **For a session on a device of an organization** (the recorded exception of
  ADR-538 section 6, until D-538-1) that device opens the item and hands it to its own VM. **Residual, stated plainly:**
  that device's runner process holds the plain value in memory while it opens it and writes it into the job spec on
  the helper's standard input over its SSH channel (never an argument, a file of the runner, an event or a log line),
  as it holds every other credential of that device today; in the VM, its root - the session - can read it.
- **Audit.** Every use is the hub's `vault.use` (the tool, the task, the session, a refusal's reason), never content;
  the runner logs only the count of placed items (`runner.workvm vault_placed`).
- **Decisions recorded here** (not decided by ADR-904; the option closest to the existing patterns): a parameter
  `vault` of `workvm_exec` and `test.run` instead of a dedicated operation (as `env`); the tool names `work_env` and
  `test_env` of S1a plus `vm_file`; one release per item (a new one replaces it) as the hub-side form of "at most one
  task"; the release also for a masked environment, not only for the file - the session can print an environment
  variable in a form the masking misses as easily as a file; the release needs the task's owner as the caller, also
  for an item of a workgroup's or organization's collection; the writer rule of decision 3 read literally (decision
  of the main agent of this stage): "only in tasks whose workgroup has no writer but the owner" - no other member with
  write access and no write release to support, in any organization, so a business item of a team workgroup the
  owner alone writes may reach that task's VMs - while a personal item keeps decision 13 (the owner's private
  organization), as for every other use of it; masking in the VM's helper, where every copy of the
  output begins, instead of the runner, which would have to keep the values for the job's life; the items opened
  only right before the job starts - for `workvm_exec` after its mirror, for `test.run` in the run VM's turn after its
  helper check, never before a wait in the capacity queue, so the hub's decision is the one at the start and a
  revocation, the end of the release, another writer or a support write release during the wait is honoured (the run
  ends `error`, `vault_refused`, unstarted, the reason as its tail); a test run additionally asks the hub before its
  VM is obtained without opening anything (`vault.vm.precheck`), so a refusal known then fails the operation with its
  reason and no VM is used.
- **Not in S1c.** SSH forwarding (S1d), the vault view of the web client, the release from the web client.

## Alternatives considered
- **Use the operator's staff vault.** Rejected by the owner: it is internal to the operator; agent needs its own.
- **Secrets as files in work VMs.** Rejected: a VM image, a log or a compromised session would expose them (E-37).
  Amended by ADR-904 decision 3 for the items their owner releases for one task (section S1c above).
