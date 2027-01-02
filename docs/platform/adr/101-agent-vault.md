# ADR-101: Agent vault – a vault of agent.dfx.swiss only for agents: they use secrets without seeing them

Status: Proposed (2026-11-26, DOC-11; concept only – **not commissioned**: nothing is built until the owner decides,
[E-38](../KONZEPT.md#e-38)); **stage 1 and the SSH forwarding of stage 2 commissioned by [E-74](../KONZEPT.md#e-74) (2026-12-10)** as stage S1 of
[ADR-904](904-hosted-session-with-the-owners-full-capabilities.md); decision 1 amended by ADR-904 decision 2 (personal
collections sealed under the user's credential key `CK`), decision 2 and its rejected alternative "Secrets as files in
work VMs" amended by ADR-904 decision 3 (masked environment and per-item plain values in a work VM, per item, off by
default, at most one task and 8 hours, audited, only in workgroups without another writer).
Target of [ADR-538](538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62), 2026-12-03): for sessions on runner devices of the platform, "the execution device" that puts a secret in place and runs the tools that use an item (decision 2, Consequences) is the central executor, never a runner device (§4); devices of an organization are part of open decision D-538-1 (§6).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28, not built yet): from its package RA-05 on, `web.request` with an item is refused to the hosts of GitHub, also where the item's `url` names one, because such a request would pass no decision about the repository.
The use of an item in a work VM stays as it is.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): decision 5 is superseded where it keeps showing a value of the personal vault for the person against their own agent with full access.
[ADR-5437](5437-the-mail-provider-login-for-the-agent-with-full-access.md) section 4 opens it: `vault show` gives one value of an item of the person's own personal collection to the person and to the person's agent with full access, which proves the act with its own key; a session still never sees a value.
Amended by [ADR-5285](5285-a-persons-agent-operates-a-sandbox-browser.md): the person's agent types a field of an item into a sandbox browser without seeing it, and `vault add --generate` makes a password nobody sees.
The sign-in by a session itself ("sign in with item X") is not part of it.

- [KONZEPT](../KONZEPT.md): [E-38](../KONZEPT.md#e-38), [E-37](../KONZEPT.md#e-37), [E-33](../KONZEPT.md#e-33), [E-32](../KONZEPT.md#e-32)
- Deviates from DESIGN.md: no
- Summary: Agent vault (Proposed, not commissioned): a vault of agent.dfx.swiss only for agents, separate from the operator's staff vault; agents use secrets by reference through platform tools (browser sign-in, mailbox, web requests, SSH forwarding, one-time codes, masked test environment) and never see them; plain text only by explicit permission per item;
  policies, audit without content, revocation at once

Concept for [E-38](../KONZEPT.md#e-38).
Builds on [E-37](../KONZEPT.md#e-37) (what the platform can do itself is a
platform tool; a session never holds the secret it names), [E-33](../KONZEPT.md#e-33) (parallel, each operation in its
own sandbox) and [E-32](../KONZEPT.md#e-32) (a working mode is never forced and never on by default).
E-32's one exception since the owner's order of 2026-12-21 is the preselected mode `coordinator` where the organization's setting `default_modes` names it, the creating person's choice ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The chosen default" and "The default is a setting").

## Context
Agents need accesses all the time: mailboxes, API keys, logins of web services, SSH keys, second factors.
Today such
secrets reach a task as plain text in its prompt – on 2026-11-26 five mailbox passwords for the registration of new
subscriptions went into task prompts, readable by everyone who reads the task, kept in the chat and in the session.
The platform already seals credentials of a user (Claude subscriptions, API keys, GitHub tokens, one mailbox) under the
user's credential key, but only for its own purposes; there is no place where an organization keeps arbitrary secrets
for its agents, and no way for an agent to use one without holding it.

The operator also runs an internal password manager for its staff (a Vaultwarden behind passkey sign-in).
That one is
for people and stays internal; agent.dfx.swiss gets its own vault, separate in data, keys and operation.

## Decision (proposed)
1. **Items and collections.**
   An item holds one secret of a kind: login (address, user, password, sign-in URL),
   API key or token, mailbox (IMAP/SMTP), SSH key, TOTP seed, certificate, secure note.
   Items live in collections of an
   organization or a workgroup, with name, purpose, owner, tags and an optional expiry.
   Sealed end to end under the
   keys of the existing key model (the collection's scope key); the hub stores ciphertext and metadata it needs for
   routing only.
2. **Use without seeing (the default).**
   A task refers to an item by name or ID; platform tools put the secret in place
   on the execution device, never in the session, the chat, a log or the audit:
   - platform browser: "sign in with item X" fills the login form in the browser sandbox;
   - mailbox: "newest mail from Y in item Z" (the tool of E-37);
   - web requests: a request with the item's key as header; secrets in the answer are masked;
   - SSH and Git: the key is forwarded into the work VM as an agent connection, never as a file;
   - second factor: the session receives only the current one-time code, never the seed;
   - tests and builds: secrets as environment of a test VM, masked in every output.
3. **Plain text only by explicit permission.**
   Per item a person may allow that a session reads the plain value
   (for software that cannot be driven otherwise); off by default, limited in time, audited.
4. **Who may use what.**
   Per item a policy names the workgroups, tasks, working modes and tools that may use it.
   A
   request outside the policy is refused with a visible reason; an agent may ask for an item it lacks – the owner
   approves with the passkey (E-05 initiates, never decides).
5. **People.**
   A vault view on agent.dfx.swiss: add, share with workgroups, edit, rotate, revoke; passkey-protected
   like every write; parity in the agent tool and MCP (E-04) without any plain value in their output.
6. **Audit and alarms.**
   Every use is a row of the audit (who, which item, which tool, when, result) without content;
   unusual use (new tool, new device, burst) raises a notification.
   Revocation takes effect at once on every device.
7. **Separate from the internal vault.**
   No synchronisation with the operator's staff vault; an item moves only when a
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
only the owner can open.
Stage S1a builds the foundation; nothing of it uses an item yet.

- **Items and collections (decision 1).**
  A vault item record (`04-crypto.md` §4.4a, `agent_hub.crypto.vault` with
  its runner copy): the credential record's form with `scope`/`scope_id` - `cred` and the owner (personal), `wg` or
  `org` and that scope - sealed under the collection's current key epoch (`CK`, `WK`, `OK`) and signed by its author.
  A reader accepts as author of a personal item the owner or the owner's own agents, never a device (04-crypto.md
  §4.4a); of a workgroup's or organization's item a writer of it in the state of the verified log in which the
  collection's epoch was the record's epoch, so an item stays readable after its author lost the right or a new
  pairing replaced the agent that wrote it.
  Kinds: `login`, `api_key` (an API key or token), `mailbox`, `ssh_key`, `totp`, `certificate`, `secure_note`; the
  body `{name, purpose?, tags?, fields}` (`contracts/vault/<kind>.json`).
  The hub keeps the row in `hub.vault_item`
  (hub migration `20261210225037_vault_items`): the record as sent and only the routing metadata (collection, kind,
  version, epoch, expiry, policy, revocation; ADR-003).
  Who reads and writes is who holds the key: the owner for a
  personal collection, readers and writers of a workgroup, members and admins of an organization (`agent_hub.vault`).
- **Who may use what (decision 4).**
  Per item a policy: the workgroups whose tasks may use it, the tasks (or every
  task of those workgroups) and the tools (or every tool of `browser`, `mail`, `web_request`, `ssh`, `totp`,
  `test_env`, `work_env`).
  A workgroup's item is usable in its workgroup by default, every other item nowhere until
  its policy names workgroups.
  A personal item is released only to workgroups of the owner's private organization
  (private, created by the owner, no other user a member: `agents.hosted.in_private_org`, the check of the hosted
  orchestrator) in which the owner is the only member with write access and that has no active write release to support (ADR-096, which makes
  the support people writers), never to a workgroup of a team organization, and serves only the
  owner's own tasks there - the release of a personal capability of rule E-72 point 1B as ADR-904 decision 13 decides
  it (`agent_hub.vault.store.owner_only`, `403 forbidden` at the release).
  The hub decides every use (`POST /v1/device/vault/items/{id}/use`, rule E-76, right `device:session`).
  Which device
  asks follows rule E-62 (the Target line above, ADR-538 §4, ADR-904 section 3): for a session on a platform device
  only a valid central executor (named in a valid central certificate, `central.store.is_executor`) assigned to the
  session's workgroup - the shape of `tasks.completion._central_session` -, never the runner device the session runs
  on (`403 forbidden`); for a session on a device of an organization, the recorded exception of ADR-538 §6 until open
  decision D-538-1, only that device (`contexts.store.own_session`).
  One exception: the target of a placed `test.run`, an own device of the organization, asks for the items of that run while its attempt runs ([ADR-1776, amendment of 2026-12-28](1776-placed-test-runs.md#amendment-of-2026-12-28-the-hub-knows-the-vault-items-of-a-run)).
  The session must not have ended, and the item
  is asked for the session's task; the device gets the sealed record only when it holds the collection's key
  (otherwise the item is not found) and nothing refuses it (`revoked`, `expired`, `workgroup`, `task`, `tool`,
  `owner`), with the reason visible.
  For a personal item the hub checks decision 13 again at each use (`owner`): any
  other member of the organization added after the release, a further writer of the workgroup or a write release to
  support ends its use there.
  Working modes are not part of the policy (ADR-904 decision 11 (a): no new mode).
- **Audit and revocation (decision 6).**
  `vault.put`, `vault.policy`, `vault.revoke` and `vault.use` (with the tool,
  the task, the session and, for a refusal, its reason) carry no content.
  A revocation is a mark that takes effect at once for
  every device, which asks the hub at each use; the hub never deletes an item, and every change keeps the
  old values without the ciphertext in `row_history`.
  Rule [E-66](../KONZEPT.md#e-66) forbids a deletion of the hub's own accord, not one by the item's owner; a function for that is not built.
- **People (decision 5), agent tool part.**
  `agent-platform vault list|add|rotate|revoke|policy` (11-agent-access.md
  §8.4): fields only from stdin, never printed; `list` opens and checks every item and shows name, purpose, tags and
  metadata.
  No step asks for a confirmation; every confirmation of ADR-904 stays an optional setting of the owner
  (rule E-11).
  After a rotation of the owner's `CK` the agent tool seals every personal item again under the new
  epoch (`credentials rotate`, `vault.reseal_personal`, `vault_resealed`); the hub takes it as `version + 1`.
  A
  personal item a replaced agent of the owner wrote is re-signed by the actor in the same step, also under the
  newest epoch (ADR-082 §9.14, "never orphan"); `vault list` names it `author_not_writer` with the repair.

Not built in S1a (later pull requests of ADR-904 stage S1): the use without seeing (web requests, browser sign-in,
mailbox, one-time codes), the masked environment of test and work VMs and the per-item plain value (decisions 2 and 3,
ADR-904 question 3), SSH forwarding (brought forward from stage 2), the vault view of the web client with its test
vectors of the record (decision 5), notifications on unusual use (decision 6), requests for items by agents.
Open:
the web client's rotation of `CK` (job 5, `jobs/credential-rewrap.ts`) does not yet seal the personal vault items
again - it has no vault record code before that view; until it does, the agent tool's next `credentials rotate` -
also when nothing is owed and no agent was replaced (`credkey._rotate`, `vault_resealed`, also 0) - or its next
rotation re-seals what the browser's rotation left under the older epoch.
(Closed by S1e below: the web client's
rotation re-seals the personal items itself.)

## Stage 1 as built (S1b, ADR-904): web requests without seeing the secret

The first tool of decision 2: the operation `web.request` (class `write`, ADR-094; 03-api.md section 9, 05-runner.md
section 12.3b, `agent_runner.vaultuse`).
A session names an item by its ID and the request; it never gets the secret.

- **Where it runs (rule E-62).**
  The device that executes the operation asks the hub for the item at each use
  (`POST /v1/device/vault/items/{id}/use`, tool `web_request`, audited as `vault.use`), opens it in memory, puts the
  secret in place and sends the request itself - never the session, the chat or a work VM.
  The hub answers the record
  only to the device rule E-62 names: for a session on a platform device the central executor that serves its
  workgroup, for a session on a device of an organization that device (ADR-538 section 6).
  `web.request` is one of the
  credential types the hub routes to a central executor (`central.store.needs_credential`), like `mail.find` and
  `dfx.debug`.
  Until a central executor takes such operations (ADR-538 steps P2 and P4), a session on a platform device
  is executed by its runner device as every credential operation is today; the hub refuses that device the item, so the
  operation fails `rights_denied` with that sentence and nothing is sent.
  On a device of an organization it works now.
- **Which items, where they go.**
  Kinds `api_key` and `login`.
  The owner fixes where the secret goes, in the item's
  fields (`contracts/vault/api_key.json` gains `query` and `prefix`): an `api_key` in the header its `header` field
  names (with its `prefix`, default `Bearer ` for `Authorization`) and/or in the query parameter its `query` field
  names, `Authorization: Bearer` when it names neither; a `login` as basic authentication.
  A session never names the
  header or parameter and may at most choose among the places the owner named - so it cannot put a key into a data
  parameter that the endpoint would publish or echo in a form the masking misses.
  An item goes only to the origin
  (scheme, host, port) its `url` field names; an item without `url` is never sent - so no session can send a key to a
  host of its own choice.
  Every address the host resolves to must be public (no loopback, private, link-local,
  metadata, NAT64, 6to4 or IPv4-compatible address), the connection goes to the checked address with the host as TLS
  server name, a redirect is not followed, no environment proxy is used, and the body is asked for and read as stored
  (`Accept-Encoding: identity`), so the read bound counts the bytes received.
- **The answer.**
  Status, at most 50 headers and the body (UTF-8 text, at most 1 MiB read, at most 200 KiB returned),
  every occurrence of the secret - as it is, URL-encoded, Base64 (also `username:password`) and JSON-escaped -
  replaced by `[hidden]` before anything is cut, with the count of the replacements.
  The bounds are answer bounds
  (`tests/platform/fixed_limits.json`), no count of things people create (A5).
- **Refusals with their reason (E-05).**
  The hub's reasons (`revoked`, `expired`, `workgroup`, `task`, `tool`, `owner`)
  each with the owner's remedy; a device that may not ask; an unknown item or one whose collection key the device does
  not hold; an item that does not verify (author not a writer, signature, epoch, fields); a kind or place that does not
  fit; another origin.
  A failure without an answer is retried only for `GET` and `HEAD`.
- **Audit without content (decision 6).**
  Besides the hub's `vault.use`, each attempt after the item opened is
  `vault.web_request` (the item as target; scope, method, host, status, bytes read, outcome) - never the secret, a
  header, the path, the query or the body.
- **Not in S1b.**
  The item is named by its ID only: its name is sealed and the hub cannot match it (ADR-003); a name
  needs a listing of the items a session may use, which a later step adds.
  No dedicated MCP tool: sessions use
  `request_operation` like `loki.query`.
  The environment of work VMs, a plain value in a VM, SSH forwarding and the web
  view stay later steps of stage S1.

## Stage 1 as built (S1c, ADR-904): vault items in work and test VMs

ADR-904 decision 3 amends decision 2 above (and E-37 and E-08's "no credentials in the work VM") for the items the owner
names: an item may reach a work VM job or a test run as a **masked environment variable** or, for a command-line tool
that reads only a credential file, as **the plain value in a file** - per item, off by default, for one task and at
most 8 hours, audited, and only in a workgroup without a writer but the owner.
The rejected alternative below stays
rejected for every other item.

- **The owner's release (decision 3).**
  `PUT /v1/vault/items/{id}/vm` (03-api.md section 4.8; `agent_hub.vault.store.
  set_vm`, hub migration `20261211035859_vault_vm_release`): a writer of the item's collection who owns the task
  releases the item into the VMs of exactly that task for 1 to 480 minutes (default 480), or ends the release
  (`task_id` null); a new release replaces the old one, so an item serves at most one task.
  Only for a task of a
  workgroup where the caller is the only member with write access and no write release to support exists
  (`store.vm_writer`): for a workgroup's or organization's item in any organization, also a team organization
  (`sole_writer`); for a personal item only in a workgroup of the owner's private organization (`owner_only`, decision
  13 of ADR-904) - `403 forbidden` otherwise, `404` for an unknown task,
  `409 conflict` (`revoked`) for a revoked item.
  No confirmation step (E-11).
  Audited as `vault.vm` (`released`,
  `minutes`, the task) without content; the old values stay in `row_history`.
  The agent tool: `agent-platform vault vm
  --id --task [--minutes] | --off`; `vault list` shows the release.
- **Which tool, which check.**
  Three tools of the policy: `work_env` (a `workvm_exec` job's environment), `test_env` (a
  test run's environment) and `vm_file` (a file in either).
  The hub refuses each of them at every use unless the item
  has a release that names the session's task, has not ended and was set by the task's owner, and the task's workgroup
  still meets the writer rule of the release (reason `vm`, after the reasons of S1a).
  A further writer, a support write
  release or the end of the 8 hours ends the use at once; a job that started keeps what it got until it ends.
- **How a session names them.**
  A parameter, after the pattern of `env`: `workvm_exec` and `test.run` take `vault` =
  1 to 16 items `{item, name, as}` (`contracts/common.json#/$defs/vault_vm_items`): `as` `env` (default) puts the value
  into the variable `name`, `file` writes it into a file whose path is in `name`.
  Kinds and the value placed: `api_key`
  its key, `login` its password, `secure_note` its text (for a credential file such as a cloud provider's key file);
  the hub refuses every other kind for a VM tool (reason `kind`, `store.VM_KINDS`; the device decides no kind) - an SSH key is forwarded in S1d, never placed, and a one-time-code
  seed never leaves the hub.
  The formal checks (names distinct and not also in `env`) come before any VM is used; a
  `workvm_exec` with `target: "mac"` is refused (`params_invalid`): a dedicated Mac has no helper that masks.
- **Where and how it is placed.**
  The job helper of the VM (`workvm-job`, helper version 6, 13-work-vm.md section 5)
  gets the items in the job spec on its standard input, writes them into a tmpfs (`/run/workvm-vault/<job>`, 0700,
  files 0600) and never into the job's directory; the supervisor reads and removes the secrets before the command
  starts and removes the files when the command ends (a later `start` sweeps what a lost supervisor left; a reboot
  empties the tmpfs; a `start` whose unit cannot be started removes them at once).
  A VM of an older work image is
  refused (`unavailable`, nothing is placed); a test run in such a VM ends `error` with its own reason `vault_helper`
  and the sentence as its tail.
- **Masking (decision 3).**
  The supervisor masks every value in the job's output before it is written - as it is,
  Base64, URL-encoded and JSON-escaped, also across reads (a held tail) - so the answers of `workvm_exec` and
  `workvm_output`, the `workvm.run` records, the run log and the test-run log never hold it.
  The masking guards against
  a value printed by accident; the command runs as root and can always read or transform its own environment and files
  - which is why decision 3 allows this only in a workgroup without another writer.
- **Where the value travels (rule E-62, ADR-538).**
  The item is opened through the use route of S1a: the device asks
  `POST /v1/device/vault/items/{id}/use` with the tool at each job and the hub decides (rule E-76).
  The work and test
  VMs have no boot key before package P7 of ADR-538, so nothing can be sealed to them.
  The hub answers the item only to
  the device rule E-62 names: **for a session on a platform device the use is refused** (the central executor, not
  the runner, would open it, and it has no sealed path into a VM yet); it becomes possible when the central executor
  seals items to the VM's boot key (P7).
  **For a session on a device of an organization** (the recorded exception of
  ADR-538 section 6, until D-538-1) that device opens the item and hands it to its own VM.
  A `test.run` of such a session that the hub placed on another own device of the organization has its items opened by
  that target, only while its attempt runs ([ADR-1776](1776-placed-test-runs.md#amendment-of-2026-12-28-the-hub-knows-the-vault-items-of-a-run), amendment of 2026-12-28).
  **Residual, stated plainly:**
  that device's runner process holds the plain value in memory while it opens it and writes it into the job spec on
  the helper's standard input over its SSH channel (never an argument, a file of the runner, an event or a log line),
  as it holds every other credential of that device today; in the VM, its root - the session - can read it.
- **A work VM on another device (ML-18, rule E-62).**
  The device that runs a VM reads what the VM's calls carry, so it reads a placed value.
  An item therefore reaches only a VM on a device of the session's organization; it never reaches one on a platform device.
  Two places enforce that, each without relying on the other.
  The device that opens the item refuses it before the hub is asked, unless its own verified membership log proves that the VM's target is an own device of that organization (`WorkVms.credentials_allowed`); every target it cannot prove counts as a platform device.
  The refusal is `forbidden` for `workvm_exec`; a test run ends `error`, `vault_refused`, unstarted.
  It comes before the VM's task volume is opened and the workspace is sent, and is asked again right before the use.
  Reason: a VM of a device without verified keys answers no call, so a later refusal would read as a volume that did not open.
  The hub places a work VM of a session on an own device only on own devices of that organization (`agent_hub.workplace.store.eligible`), which are the boundaries of the organization [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md) section 1 names; each of them is judged alike.
  Reason for both: a work VM is placed before it is known whether a later command names an item, so without the hub's rule the same command would work or fail by the place of its VM, and without the device's check a wrong placement would hand the value over.
  Text typed into a browser VM is protected by the hub's choice of the target alone, not by the runner's check, which judges only vault items and SSH keys.
  Rejected: binding the VM to the session's own device (against E-92), the device's check alone, and the hub's choice alone.
- **Audit.**
  Every use is the hub's `vault.use` (the tool, the task, the session, a refusal's reason), never content;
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
- **Not in S1c.**
  SSH forwarding (S1d), the vault view of the web client, the release from the web client.

## Stage 1 as built (S1d, ADR-904): SSH keys forwarded into the work VM

Decision 2 ("SSH and Git: the key is forwarded into the work VM as an agent connection, never as a file"), brought
forward from stage 2 into stage S1 by ADR-904, with ADR-904 decision 9: non-production hosts with SSH forwarding,
production only through the bastion and its existing rules, an optional confirmation per session the owner may switch
on, no host key or alias names in public repositories.

- **The release (decision 3 of ADR-904, reused).**
  An `ssh_key` item reaches a work VM job only under the release of
  S1c (`PUT /v1/vault/items/{id}/vm`, `store.vm_writer`/`owner_only`): for one task, at most 8 hours, set by the
  task's owner, in a workgroup without another writer, checked again at each use (reason `vm`).
  The tool of the policy
  is `ssh`, which joins `store.VM_TOOLS`; it takes only the kind `ssh_key` (`store.SSH_KINDS`, reason `kind`), and
  the tools that place a value (`work_env`, `test_env`, `vm_file`) never take an SSH key (reason `kind`).
- **The owner's confirmation per session (decision 9).**
  The release takes `confirm` (default false, never on by
  itself, E-11; hub migration `20261211055448_vault_ssh_confirm`, columns `vm_confirm`, `vm_sessions`).
  While it is on,
  the tool `ssh` serves only a session the owner confirmed (`PUT /v1/vault/items/{id}/vm/sessions/{session}`, only the
  owner who set the release, only a running session of the released task, at most `store.MAX_VM_SESSIONS` = 16 kept,
  the newest; audited as `vault.confirm`), else reason `confirm`.
  A new release or its end empties the confirmations.
  The agent tool: `agent-platform vault vm ... --confirm` and `agent-platform vault confirm --id --session`.
  **A VM of the session alone (decision of the main agent of stage S1d on decision 9, after Review 1 of #921).**
  In a
  task VM every main session of the task runs its jobs as root, so it could use the agent socket of a confirmed
  session's job.
  While the release asks for a confirmation, the hub's answer to the use says `session_vm_only`
  (`store.session_vm_only`, `POST /v1/device/vault/items/{id}/use`), and the device carries it out: the key is forwarded
  only into a job in a work VM of scope `session` of that very session (`workvm.request` with scope `session`); in a
  task VM the call is refused (`forbidden`, `ssh.SESSION_VM`) and nothing starts.
  A release without confirmation is not
  affected.
  The re-check after the validity of the hub's decision carries the same answer out: when the owner switches a release to a
  confirmation during a job in a task VM, the next re-check drops the key (`ssh.still_allowed`, code `session_vm`).
- **Where the key lives (rule E-62, ADR-538).**
  The key never enters the VM.
  The device that starts the job asks the
  hub for each item with the tool `ssh` (`agent_runner.vaultuse.ssh.open_keys`), opens it in its own memory and
  answers the SSH agent protocol itself (`ssh.Agent`); the VM gets an agent socket whose requests its job helper relays
  to the device (`workvm-job agent <job>`, helper version 7, over the device's SSH channel to the VM, as the live
  picture of the platform browser does), and the job gets `SSH_AUTH_SOCK` (`agent_runner.workvm.sshagent`).
  As in S1c
  the hub answers the item only to the device rule E-62 names: for a session on a platform device the use is refused
  (the central executor would open it and has no path into a VM before P7 of ADR-538); for a session on a device of an
  organization (the recorded exception of ADR-538 section 6, until D-538-1) that device opens it.
  **Residual, stated
  plainly:** that device's runner process holds the private key in memory while the job runs, as it holds every other
  credential of that device; the VM's root - the session - can use the agent (have it sign) while the job runs, but
  never read the key.
  With a work VM the hub placed on another device (ML-18 of [runner-host-inventory.md](../runner-host-inventory.md), behind the switch `work_vm_anywhere`), a key is forwarded only when that device is an own device of the session's organization.
  For a platform device, or one that is not proven an own one, the call is refused `forbidden` before a key is opened (`WorkVms.credentials_allowed`, section S1c).
  An open connection asks the same before each new decision of the hub and ends `refused` once the device is no proven own one (`sshagent.Link.may_use`).
  The reason is that rule E-62 lets a platform device neither read nor use a credential, and a signature on request is a use.
  An own device that holds the VM can do the same while the relay of the job is open: it can ask for signatures, and it reads the messages of the agent and the browser's screencast in the clear.
  It never gets the key, which stays on the session's device; the hub's decision on each use, the hosts of a key and the end of the relay bound that device as they bound the VM's root, and it can open no relay the session's device did not open for the job.
- **The hub decides each use (rule E-76).**
  Each answer of the hub for the tool `ssh` says how long its decision holds
  (`valid_seconds`, `store.SSH_VALID_SECONDS` = 5); an answer without it is refused by the device (`decision_missing`).
  At the start of the job, and again before any message of an agent connection - a new one or one that stays open -
  is answered after that time, the device asks the hub for each key (`vault.use`, tool `ssh`); a refusal (a
  revocation, the end of the release, another writer, a support write release, a missing confirmation, a switch to a
  confirmation outside a VM of the session) drops that key before it signs again, for the rest of the job; no key left
  ends the forwarding.
  A hub out of reach closes that connection.
- **Bounded from inside the VM.**
  At most 64 agent connections of a job are open at once (`sshagent.MAX_CHANNELS`,
  the helper's `AGENT_CLIENTS`; a further one is closed at once without asking the hub), each message at most 256 KiB,
  at most 16 binds per connection, each session ID at most 128 bytes (`ssh.MAX_BINDS`, `ssh.MAX_SESSION_ID`, OpenSSH's
  own bounds), and a flood of connections asks the hub at most once per key while its decision holds.
  After the hub
  could not be reached, the forwarding holds every further question - new connections and messages of open ones are
  closed without asking - until the hub's `Retry-After` of a `429` or `5xx` has passed, without one for the transport
  backoff of the sync client (`agent_runner.sync.backoff.Backoff`, 1 s doubling to 30 s, ADR-820 section 3.2).
  At most 8
  forwardings run at once in one VM (`sshagent.MAX_PER_VM`, a bound of the device's own relay processes); a further
  job with SSH keys is refused before the hub is asked (`manager.SSH_FULL`).
- **The owner's hosts (field `hosts`, optional).**
  An item may name the hosts its key signs in to, as known_hosts lines
  (host patterns, key type, the host's public key; at most 64; `contracts/vault/ssh_key.json`).
  The device cannot learn
  a host's name - the VM's root could claim any - but an OpenSSH client (8.9 or later) binds each agent connection to
  the host it talks to (`session-bind@openssh.com`), signed by the host's key over the session's ID.
  A key with hosts
  signs only when every bind of the connection verifies and names one of those host keys, the last bind is an
  authentication, and the data is an authentication request of exactly that session; a connection without a bind gets
  no signature of such a key.
  Only an item without the field signs for any host; a field that names no host (only
  blank lines or comments) fails closed - the device refuses the key with its reason and forwards nothing (Review 2 of
  #921).
  Which hosts are production the platform does not know and does not list: the owner keeps
  production hosts out of an item's hosts (and out of items released for forwarding), and production is reached only
  through the bastion with its existing rules (ADR-904 decision 9).
  Host keys and alias names live only in the owner's
  items, never in this repository.
- **The end, on every path.**
  The agent socket ends with the job: the relay stops when the job reaches a final state,
  when the job does not start (the device ends it at once), when the device's channel ends (the VM or the device goes,
  `stop_all` at the device's shutdown) or the relay breaks its protocol; each end kills the relay, removes the socket's
  directory (a tmpfs) and drops every key from the device's memory.
  When the relay's stream ends by itself, the
  device asks the VM for the job's state: a job that ended is `ended`, a job that still runs or a VM that no longer
  answers (it went, its channel broke) is `stopped` (`vault.ssh` `result`).
  A job may name 1 to 4 keys (`ssh_keys` of
  `workvm_exec`); `SSH_AUTH_SOCK` is the platform's (not also in `env` or `vault`); a dedicated Mac takes none.
- **Audit without content.**
  The hub's `vault.use` for every decision; the device's `vault.ssh` per key and job when the
  forwarding ends (the job, the item's scope, the count of the owner's host entries, the job's connections, the key's
  signatures and refusals, the result) - never the key, a host, a signature or a command.
  The runner logs
  `ssh_agent_started` and `ssh_agent_ended` with counts only.
- **Decisions recorded here** (not decided by ADR-904; the option closest to the existing patterns): a parameter
  `ssh_keys` of `workvm_exec` (as `vault` of S1c), for a job and not for a whole session (a job's end is the one end
  every path has; a session-wide agent would outlive the command that asked for it); the forwarded agent channel from
  the executing device instead of an agent process in the VM (the key never enters the VM, ADR-101's "never as a
  file"), relayed by the job helper over the device's SSH channel (the pattern of the browser's live picture); the
  agent written on the device against the protocol (identities, signatures, `session-bind`) rather than an OpenSSH
  `ssh-agent` there, whose destination constraints treat a connection without a bind as local use and allow it;
  RSA signatures only with SHA-2; the host restriction as host keys in the item (a name cannot be verified); the
  release of S1c reused (tool `ssh` in `VM_TOOLS`) instead of a release kind of its own; the confirmation as a switch
  of the release with confirmed sessions at the hub (one place decides, rule E-76), not as an approval of each
  connection; no `test.run` (a test VM has no use for the owner's SSH keys; a later step may add it).
  **Deviation from ADR-904 section 1 (decision of the main agent of stage S1d after Review 2 of #921):** that section names the existing
  `human.approval` operation for a chosen confirmation; the confirmation per session does not use it but a route of
  its own (`PUT /v1/vault/items/{id}/vm/sessions/{session}`, `agent_hub/vault/routes.py:214`,
  `store.confirm_session` at `store.py:673`, reason `confirm` at `store.py:752`, `agent-platform vault confirm` at
  `agent_platform/vault.py:543`).
  `human.approval` has another job: it asks a person a question whose text the
  session's guest seals under the session key ([03-api.md](../spec/03-api.md), operation types, `human.approval`), so
  the hub could not decide a `vault.use` from its answer; this confirmation is an access rule the hub must decide
  itself at every use (rule E-76).
  It stays optional and off by default (E-11) and adds no waiting code.
- **Not in S1d.**
  SSH keys in test runs, a session-wide agent, the web client's view of the release and its
  confirmation, notifications on unusual use.

## Stage 1 as built (S1e, ADR-904): the vault view of the web client

Decision 5 ("a vault view on agent.dfx.swiss: add, share with workgroups, edit, rotate, revoke; passkey-protected like
every write; parity in the agent tool and MCP without any plain value in their output"), the "web" of stage 1.
It uses
the routes of S1a-S1d only; no hub route is new.

- **Where (ADR-642).**
  The settings section "Agent vault" on the page "Connections" (`/settings/connections`), beside
  GitHub, the mailboxes and Telegram - the accesses the platform uses for the user's sessions; its view and its texts
  load on demand (`web/src/ui/settings/sections/vault`, 06-web.md section 8.5).
- **The record in the browser.**
  `web/src/core/crypto/vault.ts` is the twin of `agent_hub.crypto.vault` (04-crypto.md
  section 4.4a); `web/src/core/vault/items.ts` the twin of `agent_platform.vault`: the same body rules
  (`contracts/vault/<kind>.json`), the same checks when an item is opened (the header names the item, its collection and
  its kind; the author is the user or an active agent of the user for a personal item, never a device, and a writer of
  the workgroup or an admin of the organization in a state of the verified log in which the collection's epoch was the
  record's epoch; the signature; the scope key of the record's epoch; the body), the same sealing (version + 1 under the
  collection's newest key, `rotation_pending` while a rotation of the workgroup or organization is owed, one retry after
  `version_conflict`/`epoch_stale`).
  The shared vectors `contracts/vectors/vault.json` (section `agent_hub/vault/
  vectors.py`: one item of each collection and 14 negative vectors) are reproduced byte for byte by the hub's reference,
  by the agent tool's runner copy (`tests/platform/tool/test_vault_vectors.py`) and by the web client
  (`web/tests/core/crypto/vector-suite.ts`), so an item one writes opens in the others.
- **What the view shows.**
  One collection at a time, chosen by name: the personal one, each organization the user is a
  member of and each workgroup the user reads (from the verified logs).
  Per item its name, kind, purpose, tags,
  version, expiry and revocation; behind "Details" the policy (workgroups by name, the named tasks by their IDs on
  demand through the shared copy control, tools by name) and the VM release (until when, the confirmation per session
  and the IDs of the confirmed sessions on demand through the copy control) - the view counts neither (ADR-796 C9,
  Review 1 of #922 at 0b40592).
  Never a value: the fields of
  an item leave the core only through "Show a value" below.
  An item that does not open is "not verifiable" with its code
  and the error catalog's text (ADR-082 section 9.14).
- **What the view does**, each only where the user writes the collection (the hub's rule decides): "Add an item";
  "Change" - the rotation: new values of the fields (a field left empty keeps its stored value, which the form never
  holds) and a new expiry (an emptied date keeps the stored one), a new version; "Who may use it" - the policy, with the rule of ADR-904 decision 13 for a
  personal item in words, the hub's refusal shown with its reason; "Release into VMs" for the kinds the hub lets a VM
  tool take (`api_key`, `login`, `secure_note`, `ssh_key`), with the optional confirmation per session for an SSH key,
  and "End the release" (S1c, S1d); "Confirm a session" while the release asks for it (S1d); "Revoke", apart from the
  harmless actions and asked once (ADR-796 C13).
- **Parity (rule E-04, E-49).**
  Every action has its command (`agent-parity.md`): `vault list`, `vault add`, `vault
  rotate --merge` (new: replace only the fields on stdin, the change of the view), `vault revoke`, `vault policy`, `vault
  vm`, `vault confirm`; the re-seal of the job is `credentials rotate`.
  "Show a value" has none on purpose: decision 5
  keeps every plain value out of the tool's output (`n/a` row).
- **The rotation of `CK` re-seals personal items** (the open point of S1a, closed): right after the web client's
  rotation (`credentials/rotation.ts`) and in the job `vault-reseal` (06-web.md section 11), every personal item under
  an older epoch than the newest own `CK` that the user or a current agent of the user wrote (the tool's `_own_key`
  rule) is sealed again by the user under the newest `CK` as version + 1 with the same ID, kind, body and expiry
  (`resealPersonalVault`); an item that does not open or changed meanwhile stays for the next run.
  **The web client never
  re-signs an item a former agent of the user wrote** (disconnected, removed or replaced, signed after its replacement,
  or under an epoch only a former agent wrapped): it is left - named in the re-seal's result and shown as "not
  verifiable" (`author_not_writer`) - for `agent-platform credentials rotate`, whose re-signing follows the narrow rule
  of `agent_platform.resign` (ADR-082 section 9.14: only a replaced agent, bound by the time of its replacement, epochs
  a verified log vouches for, every log present, the hub's reason).
  Decision of the main agent of stage S1 after Review
  1 of #922: the browser holds no copy of that rule, so it does not re-sign at all.
- **Decisions recorded here** (not decided by ADR-904 or this ADR; the option closest to the existing patterns):
  "passkey-protected like every write" is the signed session the passkey sign-in opened (06-web.md section 2.6), as for
  every other write of the web client - no further ceremony per write, which would be a confirmation step E-11 does
  not allow as a default; "Show a value" only for an item of the personal collection (only the user holds its key; an
  item of a workgroup or an organization is opened by every holder of that key, ADR-904 section 3, and the view does not
  show it), one field at a time, held only in the state of the open panel - never stored, logged, put into the address
  or sent - and gone on "Hide", on another field or when the panel closes; a change sets values and the expiry only,
  name, purpose and tags stay as written - as `vault rotate` of the tool, which has no options for them; the agent
  tool's rotation gains `--merge` so a field left empty in the view has its counterpart; revoking asks once, like every
  destructive action of the web client (the tool asks nothing, E-11); a calm landing page (ADR-796, after Review 1 at
  f922b9a): the section shares the page "Connections" with GitHub, the mailboxes and Telegram and an item is a card with
  its actions, so ten cards would take the page beyond C2 (1385 px at 1470 x 923) - the section shows two figures -
  the items of the collection and the revoked ones among them, counted by the hub (`counts` of `GET /v1/vault/items`,
  over the whole collection on every page; the client counts nothing, decision of the main agent after Review 1 of
  #922 at 1b5d1af; ADR-796 C14; a count of
  current VM releases would compare the browser's clock with the release's end, a threshold of the client, so the
  release stays in each item's "Details", decision of the main agent after Review 2 at c458ab0) - and its first three
  items (`Overview`, `OverviewList`), and
  "Show all {n}" leads to the full list on the sub-page `/settings/connections/vault?collection=<key>` (`FullListPage`
  with the windowed list `settings.vault` and a search over name, purpose and tags; ADR-642: the route below its
  landing page, the navigation entry "Connections" `nested`); the items shown always belong to the collection they were
  read for, and a chosen collection that leaves the user's collections (a blocked log, a lost access) falls back to the
  personal one, which is read anew; the volume gate seeds the joined user's personal collection with 24 items
  (`counts.vault_items`, written by the user's own side in this record format, `web/e2e/volume/fixtures.ts`
  `ownVaultItems`, as its subscriptions are) and measures the section and the sub-page with rows; the choice of the
  collection and the workgroups of a policy are native options and checkboxes with a stated bound
  (`tests/scripts/list-markup.test.ts`); the
  expiry as a date (the end of that day, UTC; an unchanged or emptied date keeps the stored expiry - a change never
  removes an expiry, as `vault rotate` of the tool cannot, rule E-04; the form says so under the date); tasks, the task of a release
  and a session to confirm are named by their IDs (the policy's tasks one per line); the vector section as an area of
  `agent_hub` (`agent_hub/vault/vectors.py`), not in the copied `agent_hub/crypto`.
- **Not in S1e.**
  Filters of the sub-page beyond its search over name, purpose and tags (by kind, tag, expiry or
  revocation); a picker of tasks and sessions instead of
  their IDs; renaming an item (neither the view nor the tool changes name, purpose or tags); notifications on unusual
  use (decision 6); requests for items by agents.

## Stage 2 note (S2b, ADR-904): the owner's Telegram account as an item

ADR-904 section 9 (stage S2b) adds the eighth kind `telegram_account` (`api_id`, `api_hash` and a signed-in MTProto
session; `contracts/vault/telegram_account.json`) and the tool `telegram`, used by the operations `telegram.find` and
`telegram.send` exactly as `web.request` uses its items (decision 2): the central executor asks
`POST /v1/device/vault/items/{id}/use` for the session and the tool, the hub decides and audits the use (`vault.use`),
the device opens the item in memory, speaks to Telegram itself and the session never sees a field.
What is new for the
vault:

- **The use names its operation** (`operation_id`, required for the tool `telegram`): the hub answers only for a
  `telegram.find` or `telegram.send` of that session that the asking device executes, so an item of this tool serves
  one operation at a time and the audit row names it.
- **The tool's kind** (reason `kind`): `telegram` takes only a `telegram_account`, and a `telegram_account` reaches no
  VM tool (`VM_KINDS` does not name it) and no web request (`web.request` takes `api_key` and `login`).
- **A hold of the hub on a use** (decision 8 of ADR-904): with the owner's confirmation per message switched on
  (`send_confirm_by`, `PUT /v1/vault/items/{id}/send`; never by default, E-11), the use answer of a `telegram.send`
  carries `held_until` and `retry_after_seconds` and the device waits; the owner decides each held send
  (`PUT /v1/vault/items/{id}/confirmations/{operation}`).
  A rate bound of the hub per item (`rate`) comes with it.
- **Decision 4 and ADR-904 decision 13 unchanged**: a personal `telegram_account` serves only its owner's tasks in a
  workgroup of the owner's private organization where the owner alone writes (`owner`), released there through its
  policy; a workgroup's or organization's account where its policy says.
- **Sign-in on the owner's computer.**
  The session of the item comes from a sign-in that needs the owner (a code, the
  two-step password); the agent tool does it once (`agent-platform vault telegram`) and seals the result like `vault
  add`.
  Re-signing in (`--id`) replaces the fields as `vault rotate` does.
  The web view lists and revokes such an item
  like every other; it does not sign in (a code arrives on the owner's other devices and the client library is
  Python).

## Alternatives considered
- **Use the operator's staff vault.**
  Rejected by the owner: it is internal to the operator; agent needs its own.
- **Secrets as files in work VMs.**
  Rejected: a VM image, a log or a compromised session would expose them (E-37).
  Amended by ADR-904 decision 3 for the items their owner releases for one task (section S1c above).

## Addendum 2026-12-12: the hub stores no body of `web.request`

The owner's decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git" (ADR-111 addendum 2026-12-12).
A code host can answer a file:
the `operation.params` event of `web.request` holds the request body's size and SHA-256 and its `operation.result`
event the status, the headers, `body_bytes` and the SHA-256 of the body the session got - never a body.
