# ADR-904: A hosted session with the capabilities of the owner's local session – what exists, what changes, what stays impossible

Status: Accepted (2026-12-10, decision of the owner: "ja, starte die Umsetzung" - every recommendation of section 7
is accepted as written; the stages of section 6 are ordered, the laptop bridge last; addendum 2026-12-12: the hub stores no content of the bridge or of `web.request`).
The owner's rule of 2026-12-10 is
[E-74](../KONZEPT.md#e-74).
With the answers of section 7 this decision amends:
[E-32](../KONZEPT.md#e-32) twice - its last clause ("Dienste auf dem Rechner, die nicht aus dem Repository agent
stammen, … werden weder aufgenommen noch umgezogen") for the owner's mailbox, tracker, Telegram and browser tools
(section 2, questions 2 and 8), and its first sentence for the laptop bridge (section 4, question 5);
[E-50](../KONZEPT.md#e-50) for the laptop bridge, which reaches what lies only on the laptop and keeps its own
settings there (section 4, question 5); [ADR-101](101-agent-vault.md) decision 1 for personal collections sealed under
the owner's credential key (section 3, question 2), and decision 2 with its rejected alternative "Secrets as files in
work VMs" - and with it [E-37](../KONZEPT.md#e-37), on which that rejection rests, and the sentence of
[E-08](../KONZEPT.md#e-08) that the work VM holds no credentials - for masked environment and per-item plain values in
a work VM (section 3, question 3); and [ADR-098](098-working-modes.md) §5 for messages the owner's sessions send as the
owner (question 8).
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): section 4 and decisions 8 and 9 are superseded where they keep the laptop bridge, the approval of a held message, mail or session, or the settings of those approvals for the person against their own agent with full access.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, A11, A12 and D4).

- [KONZEPT](../KONZEPT.md): [E-74](../KONZEPT.md#e-74), [E-32](../KONZEPT.md#e-32), [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62), [E-38](../KONZEPT.md#e-38), [E-37](../KONZEPT.md#e-37), [E-08](../KONZEPT.md#e-08), [E-11](../KONZEPT.md#e-11), [E-72](../KONZEPT.md#e-72), [§5 Punkt 4](../KONZEPT.md#k-5-b4), [A7](../KONZEPT.md#a-7), [§2 Punkt 3](../KONZEPT.md#k-2-b3)
- Deviates from DESIGN.md: no
- Summary: Design for a session the owner starts on agent.dfx.swiss that can do what the owner's local Claude Code session on the laptop does, business and private alike: every capability of the local session is mapped to "possible today", "possible with a named change" or "not possible";
  the credentials move into the agent vault of ADR-101, sealed under the scope key of a collection of the owner's private organization or of a DFX workgroup (readable by that scope's key holders) or, for items only the owner should read, of a personal collection under the owner's credential key (decision 2), and put in place by the central executor (secrets under the hardware key are re-issued,
  never exported); acting on the laptop needs a new, opt-in laptop bridge of the owner's agent tool, and a laptop that is off answers at once; the owner's personal capabilities reach a task only where the owner released them (E-72); who can read private content is stated per party; thirteen numbered decisions of the owner, each with a recommendation, all accepted on 2026-12-10 (E-74);
  built stage by stage, the laptop bridge last

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-10 (verbatim): "ich will dass ich auf agent.dfx.swiss eine claude session starten kann die auf
agent gehostet ist, jedoch zu 100% die selben berechtigungen hat und alles tun kann, was du hier tun kannst".
"Du hier"
is the owner's local Claude Code session on the laptop.
Asked to choose between business only, remote control of the
local session, and everything including private matters, the owner chose the last: "Wirklich alles, auch Privates".
That replaces the owner's earlier personal rule that private matters never run on agent.dfx.swiss.
Where private and
business sessions run is decided in question 12: private ones in the owner's private organization
([§2 Punkt 3](../KONZEPT.md#k-2-b3)), business ones in the DFX organization.

What the local session has today (inventory by kind, no names):

1. Claude Code with the team plugin of the dfx marketplace, the owner's personal memory (about 200 rule files kept in a
   private repository of the owner), own hooks, own status line, permission mode "bypass".
2. MCP servers: two mailboxes (one business, one private), a project-tracking service, Telegram, the public Claude
   documentation, browser developer tools against the local Chrome and against a remote Chrome, and a browser
   extension that drives the local Chrome.
3. A full shell on the laptop (macOS): local files, the owner's open Chrome window through AppleScript, the macOS
   keychain, Finder and other apps.
4. SSH to company hosts through tunnel aliases; the bastion rules apply to production.
5. Command-line tools holding credentials: GitHub, `dfx-debug`, an accounting service, dashboards, uptime monitoring,
   production logs, DNS/CDN, the operator's staff password manager, a cloud provider, the container runtime and
   registry, the package registry, and `agent-platform` (keys in the keychain).
6. Local secrets encrypted to a non-exportable key on a hardware security key plugged into the laptop.

What a platform session is (binding today): Claude Code runs in a sandbox with the file tools on its workspace and the
platform tools only; `Bash`, `WebFetch`, other MCP servers, own hooks and the bypass mode are denied by managed settings
and by the operating system layer ([05-runner.md](../spec/05-runner.md) §4.1, §4.2; [ADR-045](045-final-attack-gate-hardening.md)).
Everything that executes runs in the session's work VM, where everything is allowed ([E-08](../KONZEPT.md#e-08),
[ADR-059](059-work-vm-on-request.md)); everything that needs a credential is a platform operation executed by the
central executor ([E-62](../KONZEPT.md#e-62), [ADR-538](538-a-runner-is-only-hardware.md)); credentials are stored
centrally ([E-50](../KONZEPT.md#e-50)); a session acts as the agent of its task, so every writer of the task reaches
what the task may use ([E-72](../KONZEPT.md#e-72)); and nothing of agent runs on a user's computer except a Claude
session that steers the platform ([E-32](../KONZEPT.md#e-32)).

This decision keeps that model. "100 %" is therefore reached as **the same outcomes by the platform's means**, not as
the same mechanism: the session keeps its sandbox and does its work through operations and its work VM.
Where an
outcome cannot be reached that way, section 2 says so.

## Decision

### 1. Kept as they are

- **Model access only from the platform.**
  The session uses the subscriptions the platform manages
  ([ADR-703](703-subscriptions-my-tasks-may-use.md), [ADR-538](538-a-runner-is-only-hardware.md) §3); never
  `claude sync`, `claude connect` or `setup-token` from a session or a work VM.
  The model is chosen per task
  ([ADR-641](641-choose-the-model-of-every-task.md)).
- **Git and GitHub only through the platform operations**, as the owner's GitHub identity with signed commits
  ([ADR-628](628-github-identity-of-the-task-owner.md), [ADR-078](078-github-identities.md),
  [ADR-113](113-github-account-private-org-and-company.md): in the private organization every write uses the owner's
  own connection).
- **The session sandbox** ([05-runner.md](../spec/05-runner.md) §4): no shell, no foreign MCP server and no own hook in
  the session itself.
  Every new capability below is a platform operation or a tool of the work VM.
- **The hub stays blind** ([ADR-003](003-zero-knowledge-hub.md)), and the agent vault stays separate from the
  operator's staff vault ([ADR-101](101-agent-vault.md) decision 7).
- **No approval as a precondition** ([E-11](../KONZEPT.md#e-11)): every confirmation this design mentions (a
  confirmation on the laptop, a `human.approval` before a message or a production session) is an optional setting the
  owner chooses, never a default the platform imposes.
  A chosen confirmation uses the existing `human.approval`
  operation or the laptop's own dialog; a stage that adds a new waiting code adds its row to
  [15-prerequisites.md](../spec/15-prerequisites.md).
  Note (2026-12-11, stage S1d): the owner's confirmation per session of SSH forwarding (decision 9) is a switch of
  the vault release that the hub decides at every use (rule E-76), not a `human.approval`, whose text the guest seals;
  the deviation and its reason are recorded in [ADR-101](101-agent-vault.md), stage S1d, "Decisions recorded here".
  Note (2026-12-11, stage S2a): the owner's confirmation per message of `mail.send` (decision 8) is likewise not a
  `human.approval` but a hold the hub decides at every use (section 8 below, "Deviations").
  Note (2026-12-11, stage S2b): the owner's confirmation per message of `telegram.send` (decision 8) is likewise not a
  `human.approval` but a hold the hub decides at every use (section 9 below, "Deviations").

### 2. Capability map

Legend: **today** – possible on the platform now; **change** – possible with the named change (the stage of section 6
that lists the row, or the question the row names); **no** – not possible, with the reason.

- #: 1a
  - Local capability: Claude Code with the strongest model
  - Status: today
  - How on the platform: Model per task ([ADR-641](641-choose-the-model-of-every-task.md)); every session is a full Claude Code session.
- #: 1b
  - Local capability: Team plugin of the dfx marketplace
  - Status: today (skills) / no (hooks, commands, MCP of the plugin)
  - How on the platform: An admin of each organization names the plugin's repository as skill source ([ADR-433](433-organization-skill-sets.md)); the skills reach every session's harness (the repository needs the manifest of ADR-433, a step in that repository).
    The plugin's hooks, slash commands and MCP servers are not loaded: managed settings allow only the platform's ([05-runner.md](../spec/05-runner.md) §4.2).
    Rules of the plugin that must be enforced become hub gates (ADR-433, follow-up list).
- #: 1c
  - Local capability: Personal memory (about 200 files)
  - Status: today (index + reading on demand) / change (delivery at start)
  - How on the platform: Today: personal rules ([ADR-344](344-personal-harness-rules.md), level 4 of [ADR-478](478-harness-rules-on-four-levels.md), at most 20 000 characters) hold the index and the hard rules; the session reads the rest with `github.checkout` of the private memory repository into its workspace.
    Change (stage S3): a **personal knowledge source** - the owner names a repository and manifest once, pinned and delivered read-only at every start like ADR-433 at the personal level.
    Writing the memory is a signed commit to that repository through `github.commit` (today).
- #: 1d
  - Local capability: Own hooks, own status line
  - Status: no (as such)
  - How on the platform: Managed settings allow only the platform's hooks ([05-runner.md](../spec/05-runner.md) §4.2): an own hook would run code outside the sandbox.
    What a hook enforces becomes a personal rule or a platform gate; the status line is the platform's ([ADR-105](105-claude-code-view-as-task-default.md)).
- #: 1e
  - Local capability: Permission mode "bypass"
  - Status: no (in the session) / today (as outcome)
  - How on the platform: The bypass mode is disabled in the session (`disableBypassPermissionsMode`).
    The outcome - no question before an action - is the platform's default: the work VM allows everything, operations need no approval unless technically required ([E-11](../KONZEPT.md#e-11)).
- #: 2a
  - Local capability: Two mailboxes, reading
  - Status: today
  - How on the platform: Mailbox credentials released to the workgroup, read with `mail.find` ([ADR-099](099-mailboxes-read-by-the-platform.md)); the business mailbox in a DFX workgroup, the private one only in the private organization.
    Requires mailbox access by password (IMAP); a mailbox that allows only the provider's own sign-in needs stage S2.
    Built with stage S2c (note in section 6): such a mailbox is signed in once by its owner with `agent-platform mailbox signin` and read with `mail.find` like any other.
- #: 2b
  - Local capability: Mailboxes, drafting, sending, labels
  - Status: change (built: stage S2a, section 8)
  - How on the platform: New operations `mail.draft`, `mail.send`, `mail.label` on a released mailbox, executed by the central executor (stage S2, question 8); on a mailbox with an IMAP password only - one with the provider's own sign-in (stage S2c) is refused with that reason until a later step adopts `mail.oauth.access`.
    Before S2a [ADR-098](098-working-modes.md) §5 kept outside messages content-free (amended there for the owner's own mailboxes) and [ADR-640](640-business-agent.md) proposes only `report.mail`.
- #: 2c
  - Local capability: Project-tracking service
  - Status: change
  - How on the platform: Vault item of kind API key, used by the web-request tool of ADR-101 decision 2 (stage S1); a dedicated operation only if needed often.
- #: 2d
  - Local capability: Telegram, sending
  - Status: today (orchestrator channel) / change (as the owner; built: stage S2b, section 9)
  - How on the platform: The hosted orchestrator's conversation reaches the owner's linked chats ([ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md), [ADR-835](835-telegram-voice-messages-and-files.md)).
    Sending as the owner to other chats from any session: new operation `telegram.send` with the owner's credential from the vault (stage S2, question 8).
- #: 2e
  - Local capability: Telegram, reading the owner's own chats
  - Status: change (built: stage S2b, section 9)
  - How on the platform: New read operation `telegram.find` with the owner's account credential from the vault, executed by the central executor like `mail.find` (stage S2).
    The orchestrator channel of ADR-706 reads only the chats linked to the owner's bot.
- #: 2f
  - Local capability: Claude documentation
  - Status: today
  - How on the platform: Web search where the model access has it, the platform browser ([ADR-085](085-browser-as-platform-operation.md)).
- #: 2g
  - Local capability: Developer tools on the local Chrome; the browser extension
  - Status: change
  - How on the platform: Laptop bridge (section 4, stage S4): the bridge proxies the local Chrome's developer protocol, so the session drives the owner's signed-in browser.
    Without the bridge: the platform browser with a fresh profile and VNC for a person ([ADR-106](106-vnc-when-a-human-is-needed.md)) - today.
- #: 2h
  - Local capability: Developer tools on a remote Chrome
  - Status: today (platform browser) / change (that Chrome)
  - How on the platform: Browsing is the platform browser today.
    That specific remote Chrome: its developer port reached from the work VM through the SSH forwarding of stage S1.
- #: 3a
  - Local capability: Shell, files, builds, container runtime
  - Status: today (Linux, macOS) / change (the laptop)
  - How on the platform: Linux, including the container runtime: the work VM ([E-08](../KONZEPT.md#e-08)). macOS with Xcode: a dedicated Mac ([ADR-325](325-dedicated-mac.md)).
    The laptop itself, its files: laptop bridge (section 4).
- #: 3b
  - Local capability: The open Chrome window through AppleScript, Finder, apps
  - Status: change
  - How on the platform: Laptop bridge (section 4), only while the owner is logged in on the laptop and macOS granted the bridge its Automation right.
- #: 3c
  - Local capability: macOS keychain
  - Status: no (as a credential source, and not through the bridge, decision 6) / change (its credentials re-issued into the vault, stage S1)
  - How on the platform: Credentials move to the vault ([E-50](../KONZEPT.md#e-50): nothing lies only on one device).
    Reading keychain items through the bridge stays off (decision 6).
- #: 4
  - Local capability: SSH to company hosts
  - Status: change
  - How on the platform: Vault item of kind SSH key, forwarded into the work VM as an agent connection, never as a file (ADR-101 decision 2; its stage 2, brought forward into stage S1 here).
    The tunnel aliases become a non-secret configuration in the private memory repository or a secure note of the vault.
    Production only through the bastion; the bastion rules are unchanged (question 9).
- #: 5a
  - Local capability: GitHub CLI
  - Status: today
  - How on the platform: The `github.*` operations as the owner's identity ([ADR-628](628-github-identity-of-the-task-owner.md)); no token in the session or the work VM.
- #: 5b
  - Local capability: `dfx-debug`
  - Status: today
  - How on the platform: Operation `dfx.debug` with the sign-in the owner released ([ADR-110](110-dfx-debug-queries-by-the-platform.md)).
- #: 5c
  - Local capability: Production logs
  - Status: today
  - How on the platform: Operation `loki.query` ([ADR-775](775-production-logs-through-the-hub.md), built: [05-runner.md](../spec/05-runner.md) §12.3a), after an admin released the workgroup, and only for tasks whose sessions run on an Anthropic access.
- #: 5d
  - Local capability: DNS/CDN
  - Status: today (Pages) / change (other calls)
  - How on the platform: `cloudflare.pages_deploy` and `cloudflare.pages_rollback` ([ADR-524](524-cloudflare-pages-deployments-by-the-platform.md), built: [05-runner.md](../spec/05-runner.md) §12.4); every other call as a vault item through the web-request tool (stage S1).
- #: 5e
  - Local capability: Accounting service, dashboards, uptime monitoring, cloud provider, container and package registries
  - Status: change
  - How on the platform: Vault items: used without seeing through the web-request tool, or as masked environment of a test VM (ADR-101 decision 2) or of a work VM (amendment, question 3), for tools that cannot be driven otherwise; plain value only with the per-item permission of ADR-101 decision 3 (question 3).
    Stage S1.
    Short-lived credentials where the provider offers them come later, with ADR-101 stage 3.
- #: 5f
  - Local capability: Staff password manager
  - Status: no (by design)
  - How on the platform: ADR-101 decision 7 and its rejected alternative: the agent vault never synchronises with the staff vault.
    An item a session needs is copied into the agent vault by a person.
- #: 5g
  - Local capability: `agent-platform` (acting as the owner on the platform)
  - Status: today (reads, operations; tasks through the hosted orchestrator) / no (create and steer tasks in this session, decision 10)
  - How on the platform: Every session has the platform tools of its rights.
    Creating tasks and prompting other sessions stays the hosted orchestrator's alone ([ADR-320](320-hosted-orchestrator.md)); the session captures work through it (decision 10).
- #: 6
  - Local capability: Secrets under the non-exportable hardware key
  - Status: no (the key) / change (the secrets)
  - How on the platform: The key cannot leave the hardware by design.
    Each secret a session needs is re-issued at its provider into the vault (section 3, decision 4 (a), stage S1); recovery material stays out of hosted sessions (decision 4 (c)); no decrypting through the bridge (decision 4: (b) not).

### 3. Credentials

- **Where.**
  The agent vault of [ADR-101](101-agent-vault.md) is commissioned for this purpose (decision
  2).
  Private items live in a personal collection of the owner (below) or in a collection of the owner's private
  organization, business items in a collection of a DFX workgroup; a session uses only the items whose policy admits its workgroup, task and tool (ADR-101 decision 4).
  The
  policy limits sessions and tools, not key holders: ADR-101 decision 1 seals an item under its collection's scope key,
  so every holder of that key - the workgroup's members and the organization's admins by inherited keys
  ([ADR-058](058-admins-read-every-workgroup.md)) - can open its value in the vault view.
  For items only the owner
  should read, there are **personal collections** (decision 2), sealed under the owner's credential key `CK` like the
  owner's other credential records (a change of ADR-101 decision 1, question 2).
  Either way the central executor opens
  and puts them in place ([ADR-538](538-a-runner-is-only-hardware.md), "Target" line of ADR-101); section 5 says who can
  read them.
- **How they get there.**
  No credential is copied from the laptop's keychain or decrypted from the hardware key and
  uploaded.
  Each one is **re-issued** at its provider (a new token, key or app password) and entered once in the vault
  view or with the agent tool; then the old one is revoked where the provider allows it.
  Reason: the laptop copies stay
  valid otherwise, and the hardware key exists precisely so that its secrets never exist elsewhere.
- **How a session uses them.**
  Without seeing them (ADR-101 decision 2): web requests with the item as header, SSH
  forwarding into the work VM, one-time codes, masked environment of a test VM.
  Two amendments of ADR-101, decided
  with question 3: masked environment also in a work VM, and the plain value as a file in the work VM for a
  command-line tool that only reads a credential file - per item, limited in time and audited (ADR-101 decision 3).
  ADR-101 rejected secrets as files in work VMs because an image, a log or a compromised session would expose them;
  the amendment accepts that risk for the items the owner names and only for their time limit.
- **The hardware key** keeps the secrets that must never leave the owner's hands (for example recovery material).
  Those stay laptop-only and are not available to a hosted session (decision 4 (c)).

### 4. Laptop bridge (question 5: yes, stage S4, last)

- **What.**
  A part of the owner's agent tool on the laptop (the paired agent of [ADR-056](056-delegated-agent-access.md)
  with its own identity, [ADR-082](082-agent-own-identity.md)), run as a LaunchAgent in the owner's login session -
  AppleScript, the owner's Chrome and the keychain are reachable only from there.
  It is no execution device: it holds no
  platform key and no credential of the platform and runs no VM ([ADR-538](538-a-runner-is-only-hardware.md) §1 is not
  touched).
- **Operations** (new, class `run`, [ADR-094](094-rights-profiles-and-agent-roles.md)): `host.exec` (a command in the
  owner's account, with working directory and timeout), `host.applescript`, `host.file` (read or write a file the
  owner's account may), and `host.browser.*` (the local Chrome's developer protocol, the same tool shape as the platform
  browser).
- **What the laptop holds stays the laptop's.** A shell in the owner's account and the owner's signed-in browser reach
  what lies only on the laptop: its GitHub and Git login, its local model login, its SSH keys, browser sign-ins.
  Using
  them would bypass the rules of section 1 (GitHub and model access only through the platform) and
  [E-50](../KONZEPT.md#e-50) (nothing only on one device).
  The design therefore states: the bridge is for acting on the
  laptop itself (its files, apps and browser), never for GitHub, model access or SSH to company hosts, which keep their
  platform paths; the harness rules of the platform say so to every session, and the bridge refuses commands of the
  known credential tools (the GitHub CLI, `git push`, the model's own CLI, `ssh`, `security`) by a list kept in the
  agent tool.
  That list is best effort: a shell can always find another way to a credential the account holds.
  The
  owner accepts this residual - and the laptop-side settings below, which also live only on the laptop - as an
  exception of E-50 with question 5.
- **Who may use it ([E-72](../KONZEPT.md#e-72)).**
  A session acts as the agent of its task, so a prompt of any writer of
  the task would reach the bridge.
  The bridge is therefore a personal connection like the owner's GitHub account under
  E-72 point 1B: it serves a task only if the task is the owner's and the owner released the bridge to the task's
  workgroup.
  The same applies to the owner's personal vault items, `mail.send` and `telegram.send` as the owner
  (question 13).
- **Content path and its residual.**
  The parameters and results are session content.
  The path that keeps them from
  the runner process - sealed between the session's guest and the laptop agent's key - exists only once the guest has a
  boot key (P3 of ADR-538) and the session content is sealed (P7, with the open decision D-538-3 of
  [ADR-538](538-a-runner-is-only-hardware.md) §4a and §9).
  Until then the runner of a platform device sees every
  command and output of the bridge in plaintext, as it sees the jobs of a work VM today.
  Decision 5: before P7 the bridge
  serves only tasks on an own device of the private organization, where the runner is the owner's. The audit records type, time, outcome and duration, never a command or an output.
- **The owner's control on the laptop.**
  The owner may choose (optional setting, [E-11](../KONZEPT.md#e-11)) a
  confirmation per operation - a notification on the laptop with the command and Allow/Deny - or a standing permission
  per task and category (shell, AppleScript, files, Chrome) for a limited time.
  A menu bar switch and
  `agent-platform host off` stop the bridge at once.
  The categories "keychain" and "hardware key" do not exist
  (decisions 6 and 4).
  These settings live on the laptop on purpose: a compromised hub or central executor
  must not be able to open the owner's computer.
  [ADR-820](820-a-device-decides-nothing.md) and E-76 cover runner
  devices and guests, not a person's agent tool; the bridge is the person's own gate, like a passkey, not a policy of
  the platform.
- **Laptop off, asleep, logged out or bridge stopped.**
  The operation answers `host_offline` at once (with the time the
  bridge was last seen); the session carries on with everything else.
  With `wait_seconds` (at most 300) it waits for the
  laptop, and the owner gets a push notification "a session wants your laptop".
  A command is **never** queued for later:
  a command run hours after it was asked for may do harm in a changed state.
- **What changes.**
  [E-32](../KONZEPT.md#e-32) allows on a user's computer only a Claude session that steers the
  platform; the bridge is more, so E-32 gets a stated exception, opt-in per user.
  [ADR-484](484-cloud-task-window.md)
  ("genau nicht auf meinem gerät") stays true for the session: the session runs on the platform, the laptop only answers
  its operations while the owner lets it.
- **Built in stage S4a (2026-12-12): the bridge core with `host.exec` and `host.file`.**
  The session's device asks the
  hub (`POST /v1/device/host/request`) without the parameters (since the addendum of 2026-12-12 below: its first ask carries them
  sealed by the device, held only in the hub's memory); the hub decides every use (the owner's task, the
  release of `PUT /v1/workgroups/{wg}/host`, decision 13 at the release and at each use, decision 5: an own device of
  the private organization, the bridge connected) and holds the request for the bridge's long poll; the bridge reads
  the parameters from the session's sealed `operation.params` event (verified as the session device's; since the addendum of 2026-12-12 below it
  takes the device's sealed parameters with the request and runs them only when their stored form is that event's), asks the owner
  (on by default) unless a standing permission of the task and category covers it, runs the operation and answers with
  the result sealed under the workgroup key (an envelope in the event format, kind `host.answer`, signed by the
  owner's agent), which only the session's device opens after it verified the author as the task owner's agent; a
  refusal is a reason of a closed list, never a laptop text.
  The device's request and the bridge's long poll, each held up to 20 s, are open calls under rule [E-87](../KONZEPT.md#e-87) until the owner decides ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) sections 5 and 6).
  The existing primitives sealed what they could: the hub
  stored the envelope (since the addendum of 2026-12-12 below it holds it only in memory until the device takes it) and content-free audit rows (`host.use`: type, outcome, duration), never a command, path or
  output; the runner of the own device sees both in plaintext until P7, as decision 5 accepts.
  The stage adds the
  operation error code `host_offline` and no new waiting code: a session waits only within its own `wait_seconds`, and
  the owner's push notification while it waits (above) follows with stage S4b, together with `host.applescript` and
  `host.browser.*` (rows 2g and 3b) and the menu bar switch.
  Specification: 03-api.md sections 4.1, 4.5, 6.1 and 9,
  05-runner.md section 12.3f, 11-agent-access.md section 8.4; contracts: `contracts/changes/ADR-904.md`.
  The laptop's gate also holds: the question shows the whole command, the size and an escaped start of standard input
  or of a file's content (no control, invisible or blank character and no run of spaces hides a part); an operation runs
  at most once (the IDs of verified requests are kept on the laptop for 20 minutes, never evicted while young) and only while its `operation.params` event is at most 15 minutes old; a
  standing permission counts only within 480 minutes of its grant; a switch off at the hub (`host off` with the agent
  tool on another computer - the switch is the agent tool's, a browser cannot set it) stops a running command and
  stays off on the laptop, also when it was made while the laptop's bridge did not run: the LaunchAgent's start
  (`--respect-off`) never switches the bridge on, asks the hub first and stays off while the hub holds it off or cannot
  be asked (fail closed).
  Residual, accepted with decision 5: `host.file` never touches the agent tool's state
  directory, but a command the owner allows runs in the owner's account and can write the gate's settings
  (`host.json`) like any file of the account - the gate protects the laptop against the hub and the platform, not
  against a command the owner let run.
  Decisions 5 and 13 are enforced at the hub: with a standing permission, a
  compromised hub together with a platform device that holds the workgroup key could inject commands; the laptop's
  confirmation per operation is the gate that stops that.
- **Built in stage S4b (2026-12-12): AppleScript, Chrome, the waiting notice and the switch.**
  On S4a's path - the
  same hub decision (rule E-76, decisions 5 and 13), class `run`, sealed answer and content-free audit `host.use` -
  the bridge answers `host.applescript` (a script run with `osascript` from its standard input in the owner's home,
  the result of `host.exec`; the question shows the whole script, line by line after a mark, every invisible character
  and every line's end written out, a line ending at every line terminator of the language - for JavaScript also a
  lone carriage return, U+2028 and U+2029 -, so no code hides behind a line comment) and `host.browser.navigate`, `.snapshot`, `.click`, `.type`, `.evaluate` and `.screenshot` (the platform
  browser's tool shape: the page after each action with a snapshot of `[ref=e12]` lines; `ok: false` with `error` for
  a failed action).
  The standing permission gets the categories `applescript` and `browser`; there is still no
  keychain or hardware-key category, and a script that names the keychain, the Security framework, the password manager
  or a hardware security key, or a credential tool or store of `host.exec`'s list, is refused before the question
  (decisions 6 and 4, best effort: a script can build a name at run time - the question shows it whole).
  The bridge
  reaches only a developer protocol the owner opened on the laptop's loopback (Chrome's own switch
  "Allow remote debugging for this browser instance", whose port it reads from `DevToolsActivePort`, or a Chrome the
  owner started with `--remote-debugging-port` and named to the bridge), never another address, and works in a tab of
  its own - a window of its own opened in the background, never brought to the front, which counts as shown and
  focused while an operation's session lasts (focus emulation: a windowed Chrome delivers no input to a page it holds
  hidden, a background tab or a page once frozen; Review 1 pass 17 of #1044 at 8dea77d, defect P), and a click or an
  Enter whose input did not reach the page all the same is refused, never answered `ok`; a switch off ends a browser
  operation within a fraction of a second, also while a call waits for the
  browser, and an operation ended by off or by its time closes that tab, so nothing it started in the page keeps
  running; it uses only the `Target`, `Page`, `Runtime`, `Input`, `Fetch`, `IO`, `Network`, `ServiceWorker`, `Browser`
  and `Emulation` domains (`Emulation` only for the focus emulation of its tab, `Network` only for the remote address and address space of a response, to notice a WebSocket and
  to follow the tab's requests and navigations, `IO` only for the body of the tab's documents, `Browser` only to cancel
  a download of the tab), never a cookie or password store, and a snapshot never shows a password field's value; while
  an operation runs the browser hands every one of its requests to the bridge at its start, and one of a frame that is
  not the tab's - the owner's other tabs and new pages - goes on untouched and unkept, without a lookup of its name, as
  soon as the bridge reads it; the bridge never stops reading while an operation runs - it waits by reading, and resolves
  the names of its tab's requests in threads of its own, at most 2 s each (a name not resolved by then fails its
  request), and finds this computer's own addresses before it pauses anything (at most 10 s; not found by then, or the
  lookup ended with an exception, the operation's result says `this computer's own addresses could not be found:` and
  why, the next operation looks again, and while they were never found every address counts as this computer; Review
  1 passes 21 and 22) - so the owner's tabs are not held by the bridge's lookups or waits: in a headless and a windowed
  Chromium, during a `type` with `submit`, a `navigate` to a page with four names whose lookups take 3 s each and a
  first operation whose lookup of the own addresses takes 3 s, an owner's page opened during the operation asked its
  site within about 0.03 s of the same page opened just before with nothing paused (measured on the test machine:
  0.018-0.045 s against 0.015-0.025 s; 0.9 s and 11.9 s at 3ffb8b6, 2.6 s at 0cb6abb; the figures depend on the
  machine), and an owner's page already open paused 0.061 s at most at a 50 ms beat (its responses alike) (Review 2 of #1044 at a349734, defect 1, at d08ad41, defect 2, and at 3ffb8b6,
  defects 1 and 2).
  The tab never reaches this computer - the browser's own developer endpoint, whose origin
  could read every cookie and tab, or the owner's local services: a `navigate` to an address of this computer
  (loopback, unspecified, link-local, its own addresses) or to the endpoint's port is refused, and while an operation
  runs every request of the tab is paused and failed when it goes to the endpoint's port, to such an address or to a
  name that resolves to one (also a redirect, a `location` set by `evaluate` or a `fetch`); every response of the tab is
  paused as well, and one whose name the browser resolved otherwise than the system is failed before the page gets it -
  when the browser reports the loopback as its address space, or a local network while every address the system
  resolved for its host is public, such as this computer's own address in its network (Review 2 of #1044 at aab3c99,
  defect 3); behind a proxy the browser reports the space as unknown and connects to the proxy, so this check does not
  apply there (Review 2 at a349734, defect 4) -, and any other response that arrives from this computer all the same
  ends the operation (behind a proxy that is the proxy's address, so a proxy on this computer ends every operation; a
  response from an own address that is public itself, or of a host the system resolved to a private address, is caught
  only so, after the browser received it); both close the tab, and such a request may have reached the service once.
  The tab opens no WebSocket at all (defect 2): the protocol names no address a WebSocket connected to and it is paused
  by no check, so every document of the tab and its frames gets, before its own script, a script whose replacements
  the page can neither redefine nor remove but may assign over (writable, so a page's own assignment in strict mode
  works; its replacement can only call the bridge's, Review 2 at a349734, defect 5) that makes `WebSocket`,
  `WebSocketStream` and `WebTransport` throw, every document is fulfilled with the policy `connect-src http: https:
  data: blob:`, under which the browser refuses a WebSocket before it connects (frames without a response of their own
  inherit it), and a WebSocket that appears all the same ends the operation and closes the tab - a page that needs a
  WebSocket cannot be driven in the bridge's tab.
  No request outlives its page (defect 1): the same script rejects a
  `fetch` whose request is `keepalive`, makes `navigator.sendBeacon` send nothing and `fetchLater` throw, and makes
  `window.open` and `document.open(url, name, features)` open nothing and answer `null` and
  `documentPictureInPicture.requestWindow` reject (Review 2 at a349734, defect 2, and Review 1 pass 17 at 8dea77d:
  a window's own `fetch`, called by the tab's script, is attributed by the browser to the tab's frame); a beacon, a
  hyperlink's `ping` or a policy's report that comes all the same, a prefetch and a request of the type `Other` (the
  page's icon among them, which the browser neither cancels with the page nor reports as ended, and a
  `<link rel=preload as=fetch>`) are failed at their request (an `<audio src>` sent no request in headless Chromium
  160); the endpoints of the browser's own reports (`NEL`, `Report-To`, `Reporting-Endpoints`) are dropped from every
  response, a document's and a subresource's (defect 6); a frame the browser starts in a process of its own without
  waiting for the bridge (a sandboxed `srcdoc` frame) runs before its own checks and the script stand - its requests
  are seen through the browser's own session and every one of them is failed (every request of the tab's frames that
  session sees without the frame's own session having paused it first, unless the frame was attached waiting for the
  bridge once: such a frame that moved back into the tab's process - a cross-site frame navigating to the tab's
  site - is paused by the browser's session only, and its requests and
  responses are judged there with every check; Review 2 at d08ad41, defect 2), so such a frame shows but reaches
  nothing (defect 1), and so are the requests the browser attributes to a window the tab opened, which gets the script
  and is closed; and the end of an operation waits until every `fetch` the bridge let through was answered or ended,
  also one of a window or frame gone meanwhile (an image, a script, an `XMLHttpRequest` or another subresource ends
  with its document; Chromium reports nothing of a request cancelled with its page), else it closes the tab but keeps
  its address and what the session saw, so the next operation opens the page again in a new tab under every check
  (defect 3: a page with a late `fetch` or a long poll keeps working); the residual: a request kept alive from a
  document the script did not reach - such as a window opened by a document without it - that is still open when the
  tab is closed is no longer watched once the bridge let go, and a redirect of it is then followed without the bridge's
  checks.
  `navigate` and the end of an operation wait only for the load of the tab's own page, never a frame's (Review
  2 at aab3c99, defect 4).
  A tab found at such an address is closed before
  the next operation, and `host.file` never reads a Chrome profile (`DevToolsActivePort`, cookies).
  Nothing of a page
  outlives
  an operation - a frozen page would wake when the owner shows the tab, outside every check (Review 1 pass 9 of #1044,
  defect I): the end of an operation settles the tab - every further document request of it and its frames is failed,
  its peer connections and media streams are closed, the address of its page is kept in the bridge's memory and the
  tab is sent to the bridge's empty page (no script, the same worker policy), frozen and its loading stopped, and the
  bridge waits until every navigation it let through was answered under its checks or ended, else it closes the tab
  (Review 2 of #1044, defect 1) and keeps its address and what the session saw (only off and an operation stopped by
  its time forget them; Review 2 at a349734, defect 3); the next operation that is no `navigate` opens the kept address again under every
  check (the owner's question names that address) and takes its snapshot again, and a `click` or `type` goes on only
  when the whole page is the one the session saw - the same snapshot text, neither snapshot cut, the same fingerprint
  of the whole page (SHA-256 of its markup and every form control's value and checked state) and the target's element
  with the fingerprint seen behind that ref (or, for a selector, one of the seen ones) - else it is refused and its
  answer carries the reopened page (Review 1 passes 10 to 12, defects J, K and L); every click waits until the target's
  position holds still (two reads 100 ms apart agree, at most 1.5 s, else refused), requires the element at its middle
  to be the target or inside it, and right before the press - with the pointer on it - reads again the target's middle,
  the element there and, after a reopen, the whole page's fingerprint: a moved point, another element (an overlay, a
  layer that appears on hover) or a changed page refuse it; the press itself is guarded - an event of it that reaches
  another element is stopped and the click refused (Review 1 passes 12 and 13, defect N), and a press that reached no
  element of the page at all is refused as well, as is a `type` with `submit` whose Enter did not reach the page
  (defect P) or arrived, undefended, in a text-like `<input>` (text, search, tel, url, email, password, date, month,
  week, time, datetime-local, number) whose form an Enter sends - a submit button, or its only such field - and the
  form was not sent, each with its own text; an Enter in a `<textarea>` or a contenteditable element adds a line and,
  delivered, is `ok` (Review 1 pass 18 at 07e8a55, defect Q), and so is an Enter the page took over itself - its
  `keydown` or `keypress` prevented, or the click the Enter makes on the form's submit button prevented or stopped -,
  while a form the browser does not send (a required field empty, an invalid value, a disabled submit button) is still
  refused (Review 2 at d08ad41, defect 1); the bridge's reads, refs and
  fingerprints run in a world of its own, out of reach of the page's script - the cost: what a page held only in
  itself (text typed but not sent, the scroll position, a page that answered a form) is gone between operations, a
  form of several fields is filled and sent in one `evaluate` (or by a `type` that also sends it), and a page that
  changes with every load (a varying order, a token of each load) is refused more often and clicked through
  `evaluate`; the residual: behaviour that depends on nothing in the page's markup or form state (a listener that
  chooses at random or by the server's time) can differ between the load the session saw and the reopened one; the
  sign-ins stay; no camera, microphone or screen capture starts
  in the tab (every document gets a permissions policy denying them, defect 2), and the page takes nothing of the
  owner's screen or keys - the same policy denies fullscreen, a picture-in-picture window, a keyboard lock and a
  pointer lock (the document's own policy is dropped, and a frame's `allow` cannot grant more than its parent), and the
  script rejects `requestFullscreen`, a pointer lock, a video's picture-in-picture window and `navigator.keyboard.lock`
  (`webkitRequestFullscreen` does nothing; Review 2 at d08ad41, defect 3); the tab saves no file - an attachment
  or a document the browser would not show is failed at its response, any other download of the tab cancelled as it
  begins (defect 3); the tab opens no window
  that runs: while an operation runs every new page of the browser is attached paused before its first request, and
  one the tab or its frames opened (`target=_blank`, also with `noopener`, a form; `window.open` answers `null`) is
  closed right there,
  while every other new page - the owner's - runs on untouched; a popup left from earlier is closed before and after
  each operation; the tab starts no worker at all - every document it loads gets the policy
  `worker-src 'none'`, so the browser refuses dedicated, shared and service workers before they run, frames in
  processes of their own are attached before they run and get the same checks (one the browser starts without waiting,
  a sandboxed `srcdoc` frame, gets every request failed), a service worker registration that
  appears during an operation for an origin the tab, its frames or a popup loaded is unregistered after it as a
  backstop, the tab's requests bypass the site's existing service workers, and the bridge never closes a worker of the
  owner; a document is read in bounded parts and one larger than 8 MiB is failed before it runs, and a connection to
  the browser lost during an operation (also by a message past the bridge's 32 MiB bound) fails closed - the bridge
  connects again at once and closes its tab and popups before anything else; `host off` and the
  bridge's start and end close the tab and its popups,
  `evaluate` runs without a user gesture, and the connections to the endpoint never use a proxy (Review 1 of #1044 at
  c68142f and its passes 2 to 9, Review 2 at 2eb6f0d, aab3c99 and a349734).
  The script of `host.applescript`, the expression of `evaluate`, the typed text and
  the page's snapshot, value and picture reach the hub's events only as size and SHA-256 (the stored forms of the owner
  decision of 2026-12-12).
  Residual, accepted with this section: the tab has the owner's
  sign-ins and acts as the owner - that is the purpose of row 2g -, and `evaluate` reads what the page's own script
  reads (cookies without `HttpOnly`, field values); the confirmation per operation is the gate; a
  site that needs a worker does not work in the bridge's tab; a service worker registration of the owner's that
  appears in another tab during an operation for a site the tab loaded is unregistered as well (the site registers it
  again on its next visit); after a lost connection, a document or popup the browser let go of may start in the moment
  until the bridge has connected again and closed it; the closing of peer connections is best effort (a page could
  reach an unwrapped constructor through a fresh frame of its own; capture is denied by the policy all the same), and a
  site's own permissions policy is replaced by the bridge's in its tab; a download of the owner's is never touched,
  and a page that is a PDF or another type the browser does not render does not open in the bridge's tab; and
  the owner's own addresses are found best effort (the names of the computer and its outgoing addresses).
  A session
  that waits
  with `wait_seconds` makes the hub notify the owner - the notification `host.waiting` of the task, in the app and as a
  push notification (variant `laptop`), naming only the operation, and not again for the same task while an earlier
  one is unread; the hub, not the laptop, sends it, from the admission that starts the wait.
  The four writes of the bridge (`PUT /v1/me/host`, the poll, the answer and the
  release) admit only the owner's personal agent tool: the agent a platform session holds (a hosted orchestrator or
  hosted session, `hub.agent.session_id`) is refused (`personal_agent_only`), so no session can switch the bridge on
  again, release it or answer in place of the laptop.
  Amended by [ADR-5429](5429-screens-and-the-laptop-bridge-for-an-agent-with-full-access.md) section 4: the owner's
  hosted orchestrator with full access switches and releases like the owner.
  Amended by [ADR-5552](5552-the-hosted-orchestrator-serves-the-bridge-of-its-own-computer.md): it also polls and answers, for the bridge of its own computer.
  Deviation: the menu bar switch is not built - this repository has
  no macOS app build (the agent tool is a Python package), so a menu bar app would be an unsigned, untested binary
  outside every gate; its job, switching at once, is `agent-platform host off` and `host on`, which a launcher's menu
  entry can call.
  Contracts: `contracts/changes/ADR-904.md` (stage S4b); hub migration
  `20261212145433_host_bridge_apps`.

### 5. Who can read what

For each party, what it can read of a private session and its credentials, so the owner decides knowingly.
"Platform
devices" are the operator's runner devices and the central executor ([ADR-538](538-a-runner-is-only-hardware.md)).

- Party: Hub and whoever operates the hub host
  - Private session content (prompts, answers, files, work VM, bridge commands): Ciphertext and metadata only: IDs, times, sizes, operation types, audit actions, plaintext mirrors some features need (for example the release of a mailbox, [ADR-099](099-mailboxes-read-by-the-platform.md)) ([ADR-003](003-zero-knowledge-hub.md)).
    This holds for the hub application only.
    Whoever operates the hub host reaches what the next row says for session content too, since the hub host is the central executor's host since 2026-12-16 (D-538-2 as changed, [ADR-538](538-a-runner-is-only-hardware.md) §8, "Compromised hub host").
  - Private credentials (vault items, mailbox, tokens): Ciphertext only.
    This holds for the hub application only.
    Since 2026-12-16 the hub host is the central executor's host (D-538-2 as changed, [ADR-538](538-a-runner-is-only-hardware.md) §8, "Compromised hub host").
    Whoever operates the hub host is therefore also an operator of the central executor's host and reaches what the next row says for it.
- Party: Operator of the platform devices (people with administrator rights on runner hosts or the central executor's host)
  - Private session content (prompts, answers, files, work VM, bridge commands): **Yes, in plaintext**, while the session runs on a platform device: the device processes the content ([§5 Punkt 4](../KONZEPT.md#k-5-b4), [A7](../KONZEPT.md#a-7));
    the runner process reads it until package P7 of ADR-538, and whoever controls a host can always read the memory and disk of its VMs ([ADR-538](538-a-runner-is-only-hardware.md) §4a and §8, residual).
  - Private credentials (vault items, mailbox, tokens): **Yes**: the central executor opens every credential it puts in place and every item sealed for the platform key ([ADR-538](538-a-runner-is-only-hardware.md) §5); its host's administrators can therefore reach them.
- Party: Admins of the private organization
  - Private session content (prompts, answers, files, work VM, bridge commands): Every workgroup of the organization, history included ([ADR-058](058-admins-read-every-workgroup.md)).
    If the owner is the only member and admin: nobody else.
  - Private credentials (vault items, mailbox, tokens): Items of a collection of the private organization or its workgroups: **yes**, they hold the scope key (section 3).
    Items of a personal collection under the owner's `CK` and the owner's credential records (mailbox, GitHub): no. If the owner is the only admin: nobody else.
- Party: Admins of the DFX organization
  - Private session content (prompts, answers, files, work VM, bridge commands): Nothing of the private organization.
    Business sessions in DFX: every DFX admin reads them (ADR-058).
  - Private credentials (vault items, mailbox, tokens): Items of DFX collections: yes (scope key).
    Nothing of the private organization or of a personal collection.
- Party: Administrators of an own device (if private sessions run there)
  - Private session content (prompts, answers, files, work VM, bridge commands): Everything the device runs, also afterwards ([ADR-074](074-own-device-without-terminal.md) §4).
    On the owner's own hardware that is the owner.
  - Private credentials (vault items, mailbox, tokens): What the device holds under the recorded exception of ADR-538 §6 (until D-538-1).
- Party: Writers of a workgroup the owner released personal capabilities to
  - Private session content (prompts, answers, files, work VM, bridge commands): The task's chat, results and files.
  - Private credentials (vault items, mailbox, tokens): The values of items in that workgroup's collection (members hold its scope key); of personal items, not the values (a plain value in a work VM, which a writer could have the session print, is allowed only in workgroups without another writer, decisions 3 and 13).
    They can **act** with them by prompting the owner's task: use the released vault items, send as the owner, drive the laptop through the bridge ([E-72](../KONZEPT.md#e-72), question 13).
- Party: Other members of the workgroup
  - Private session content (prompts, answers, files, work VM, bridge commands): The task's chat, results and files.
  - Private credentials (vault items, mailbox, tokens): The values of items in that workgroup's collection (scope key); nothing of personal collections or of the owner's credential records.
- Party: Model provider
  - Private session content (prompts, answers, files, work VM, bridge commands): The model requests, as with the local session.
  - Private credentials (vault items, mailbox, tokens): Plain values a session reads (question 3) and any secret that appears in a tool or command output.
- Party: GitHub, mailbox and Telegram providers
  - Private session content (prompts, answers, files, work VM, bridge commands): What the session writes there, as with the local session.
  - Private credentials (vault items, mailbox, tokens): Their own credentials.

The difference to the local session: there only the model provider and the laptop's administrator (the owner) see the
content.
A private session on platform devices adds **the operator of the platform devices**.
Decision 1 therefore
runs private content on an own device of the owner's private organization
([ADR-074](074-own-device-without-terminal.md)), where its administrator is the owner, and on platform devices only
private work the owner does not mind the operator reading - with the open point that the model traffic of such an own
device may pass the central relay depending on D-538-1 of ADR-538.

### 6. Stages (each only after its decisions)

- Stage: S1
  - Content: ADR-101 stage 1 (items, collections, personal collections, web requests, masked environment, per-item plain value) plus SSH forwarding into the work VM (ADR-101 stage 2 brought forward); the re-issue of the laptop's credentials into the vault
  - Rows: 2c, 2h, 3c (credentials), 4, 5d, 5e, 6 (a)
  - Needs the answers to: 2; 3 for work VM environment and plain values; 4 (a) for the re-issued secrets; 9 for SSH; 13 for items used by released workgroups
- Stage: S2
  - Content: `mail.draft`, `mail.send`, `mail.label`, `telegram.send`, `telegram.find`; mailboxes that need the provider's own sign-in
  - Rows: 2a, 2b, 2d, 2e
  - Needs the answers to: 8; S1 (the Telegram and sign-in credentials are vault items); 13
- Stage: S3
  - Content: Personal knowledge source
  - Rows: 1c
  - Needs the answers to: 7 (b)
- Stage: S4
  - Content: Laptop bridge
  - Rows: 2g, 3a (laptop), 3b
  - Needs the answers to: 5; 6 (keychain off); 4 (no hardware-key access); 13

Each stage is its own pull request with its own ADR changes and tests.
No new working mode or profile is added
(decision 11 (a)).

Note (2026-12-12, stage S2c: mailboxes that allow only the provider's own sign-in, row 2a):

- **Where the sign-in lives.**
  In the mailbox credential record of [ADR-099](099-mailboxes-read-by-the-platform.md),
  not in a vault item: the body takes `oauth {token_url, authorize_url?, client_id, client_secret?, refresh_token,
  scope?}` in place of `imap_password` (exactly one of the two, `contracts/credentials/mailbox.json`).
  Reason: `mail.find`
  reads only mailbox records, with their sealed release and the owner's explicit access (decision 13, E-72 point 1B as
  for every mailbox), and ADR-099 rejected a second store for one mailbox; a rotated refresh token must be written back
  by the executing device, which credential records already allow (a device-authored version under the owner's `CK`,
  as the renewal of further subscriptions, ADR-092 §2) and vault items do not.
  Section 6's "the sign-in credentials
  are vault items" is therefore met by the owner's credential key `CK` - the sealing of a personal vault collection -
  without a second record.
- **The owner's one-time sign-in** is the agent tool's only (`agent-platform mailbox signin`, OAuth 2.0 authorization
  code with PKCE through a loopback redirect, the owner's browser).
  The owner registers an own client at the provider;
  the platform keeps no client or secret of its own, and the web has no sign-in form (it shows such a mailbox, releases
  and deletes it).
- **Every use** (`agent_runner.mail.oauth.access`, the one function of the mailbox path; the writing operations of
  stage S2a are to adopt it in a later step and until then refuse such a mailbox, section 8) is decided by the hub first (`POST /v1/device/mailboxes/{id}/use`, rules E-76 and E-62, audited
  as `mailbox.use`): for a session on a platform device only the valid central executor the hub routed the
  `mail.find` to may use the sign-in - never the runner device the session runs on, also when nothing was routed (the
  rule of `vault.store.session`); that device gets `rights_denied` before anything is sent.
  For a session on a device
  of an organization that device itself (ADR-538 §6, D-538-1).
  The allowed device then gets a short-lived access token
  with the refresh token, checks the token address and the IMAP host against the public-address rule of
  `web.request`, and signs in with `AUTHENTICATE XOAUTH2`.
  Nothing is cached or scheduled on the device.
  A refused
  sign-in (`invalid_grant`) is `upstream_error` naming the remedy (sign in again).
- **A rotated refresh token** is sealed back as the record's next version under the owner's `CK` (author the device)
  with one `PUT /v1/device/mailboxes/{id}`; the hub decides the write by the same rule.
  The hub sees ciphertext only.
  The device tries no second write (rule E-76: a retry rule is no device's).
  Residual: a write that fails after the
  provider rotated the token - a conflicting change of the owner, a refusal, a hub out of reach - leaves the old
  token in the record; the next use then succeeds where the provider keeps old refresh tokens valid, and otherwise
  asks the owner to sign in again.
- **What the hub cannot narrow.**
  The parameters of `mail.find` are sealed under the workgroup key, so the hub does not
  know which mailbox an operation names.
  During an open `mail.find` the executing device may therefore use the
  provider sign-in of, and store a rotated token for, any mailbox released to that workgroup - not only the one the
  session named.
  That is acceptable: these are exactly the records the hub answers that device for the workgroup
  (`GET /v1/device/mailboxes`) and that it opens with the owner's `CK` it already holds; the decision adds no access,
  it only bounds the use to the time of an open operation of that device and workgroup, and every use is audited.
- **The owner's sign-in per provider** (after Review 2 of #997): the tool redirects to a loopback address with a free
  port and no path, as each provider matches it - `http://localhost:<port>` for Microsoft (Entra ignores the port only
  of `localhost`; the owner registers `http://localhost`, and the tool's listener answers on `127.0.0.1` and `::1`),
  `http://127.0.0.1:<port>` for Google (a desktop client takes any loopback port) and any other provider.
  The preset
  (`oauth.provider`) is sealed with the mailbox, so `mailbox signin --id` alone signs in again with the same
  parameters (Google's `access_type=offline`, `prompt=consent`) and redirect.
- **Not in this stage:** the automatic Claude login and `mailbox.check` keep signing in with a password only.
  A mailbox
  with the provider's own sign-in is therefore never the primary record (the mailbox of the automatic login): its
  writes carry `login: false`, the hub never makes such a record primary and refuses `login: false` for the primary
  one, so the user's first password mailbox becomes primary; `credentials set-mailbox` never replaces a provider
  sign-in, and the primary mailbox cannot be switched to one (`invalid_argument` `primary_mailbox`).

### 7. Decisions of the owner

Decided 2026-12-10: every recommendation below is accepted as written ("ja, starte die Umsetzung").

1. **Where private sessions run.** (a) Platform devices, readable by the operator of the platform devices (section 5);
   (b) an own device of the private organization (ADR-074), readable only by its administrator; (c) private sessions
   not at all.
   Recommendation: (b) for private content, platform devices for business; (a) only for private work the
   owner does not mind the operator reading.
2. **Commission the agent vault (ADR-101) for this**, which also takes over the owner's mailbox, tracker and Telegram
   accesses against the last clause of E-32, and add personal collections sealed under the owner's `CK` (change of
   ADR-101 decision 1).
   Recommendation: yes, stage S1 first; private items in a personal collection, business items
   that colleagues may also use in a collection of a DFX workgroup.
3. **Credentials in the work VM** (amendment of ADR-101 decision 2, of E-37 on which ADR-101's rejection rests, and of
   E-08's "no credentials in the work VM" for the items the owner names): masked environment and, per item, the plain value as a file
   for tools that read only a credential file (cloud provider, registries, accounting service).
   Recommendation: allowed
   per item, off by default, at most one task and 8 hours, audited, and only in tasks whose workgroup has no writer but
   the owner (a writer could have the session print the value).
4. **Secrets under the hardware key.** (a) Re-issue each into the vault; (b) decrypt on the laptop through the bridge
   with a touch of the key, only while the laptop is on; (c) leave them out of hosted sessions.
   Recommendation: (a) for
   everything a session needs to work, (c) for recovery material; (b) not.
5. **Build the laptop bridge** (section 4, exceptions of E-32 and of E-50: it reaches what lies only on the laptop,
   with the best-effort refusal of the credential tools as the only guard, and its settings live on the laptop), and
   whether it may start before P7 of ADR-538 with the residual that the runner of a platform device sees its commands
   and outputs.
   Recommendation: yes, as stage S4 and
   last; before P7 only for tasks on an own device of the private organization (question 1 (b)), where the runner is
   the owner's; with the confirmation per operation switched on at first.
6. **Keychain through the bridge.**
   Recommendation: no; credentials go to the vault (E-50).
7. **Personal memory.** (a) Today's way: index in the personal rules, the rest read with `github.checkout`; (b) a
   personal knowledge source delivered at every start (stage S3).
   Recommendation: (a) now, (b) when the index proves
   too short.
8. **Writing to outside people as the owner** (`mail.send`, `telegram.send`): this amends ADR-098 §5 (content-free
   outside messages) for the owner's own mailboxes and accounts.
   Recommendation: allow it; the owner switches on a
   confirmation per message (`human.approval`, optional setting under E-11) for the first weeks.
9. **SSH to company hosts.**
   Recommendation: non-production hosts with SSH forwarding in S1; production only through
   the bastion and its existing rules, with an optional confirmation per session the owner may switch on; no host key or
   alias names in public repositories.
10. **Task steering from this session** (create tasks, prompt other sessions, as `agent-platform` does locally).
    Recommendation: no change; the session captures work through the owner's hosted orchestrator
    ([ADR-320](320-hosted-orchestrator.md)), which already has exactly these tools.
11. **How the session is chosen.** (a) Every session of the owner gets what its rights and the owner's settings allow,
    no new mode; (b) a working mode "full capabilities" switched on per task ([E-32](../KONZEPT.md#e-32): never on by
    default).
    Recommendation: (a): the capabilities are operations, vault policies and releases, which already decide
    per task; a mode would add a switch and no protection.
12. **Business or private per task.**
    Recommendation: the owner chooses the organization when the task is created (the
    private organization or DFX); no automatic classification, and a private item is never shared into a DFX
    collection.
13. **Releases of personal capabilities** (E-72 point 1B applied to the bridge, personal vault items and messages as
    the owner).
    Recommendation: release them only to workgroups of the private organization where the owner is the only
    writer; in DFX workgroups only business items, never the bridge.

### 8. Stage S2a: writing to a released mailbox (built 2026-12-11)

Row 2b, decisions 8 and 13; Telegram is stage S2b, mailboxes with the provider's own sign-in stage S2c.

- **Operations.**
  `mail.draft` (a plain-text draft in the drafts folder, IMAP `APPEND` with `\Draft`), `mail.send`
  (SMTP over implicit TLS with the mailbox's sign-in, then a copy in the sent folder unless the record says the server
  keeps one, `smtp_saves_sent`) and `mail.label` (flags and keywords of one mail of a `mail.find` answer, `UID STORE`,
  and a move to inbox, spam, archive or trash, `UID MOVE`).
  Class `write`, no dedupe fields (a session gives `mail.send`
  an `idempotency_key`, the harness rules say so), routed as credential types to the central executor (rule E-62) and
  executed there by `agent_runner.mail.executors` like `mail.find`.
  Bounds: at most 50 addresses in `to`, `cc` and
  `bcc` together, an address without display name, a subject of one line of at most 998 characters, a body of at most
  65 536 characters, at most 10 flags per list (`tests/platform/fixed_limits.json`).
  **No attachments in S2a**:
  `mail.find` answers no attachment, so there is no safe source of one, and the files of a session's workspace have no
  path to the central executor; a later stage may add one.
- **Sign-in.**
  The three operations sign in with the mailbox's IMAP password (SMTP with the same user and password).
  A mailbox with the provider's own sign-in (`oauth`, stage S2c, built after S2a) fails them visibly before the hub
  is asked (`upstream_error`, "… do not use yet; nothing was sent or stored", audited as `mail.write`); adopting
  `agent_runner.mail.oauth.access` for them is a later step.
  Their device decision has its own address,
  `POST /v1/device/mailboxes/{id}/write-use`, because stage S2c's `POST /v1/device/mailboxes/{id}/use` (the provider
  sign-in of `mail.find`) has another body, right and answer.
- **Credential record.**
  The `mailbox` body gains the optional `smtp_host`, `smtp_port` and `smtp_saves_sent`
  (password form only); without
  an SMTP server a mailbox sends nothing (`upstream_error` with the remedy).
  The agent tool sets them (`mailbox add` /
  `change`); the web client keeps them when it changes a mailbox.
- **The hub decides each use (rule E-76, `agent_hub.mailboxes.writing`).**
  Before it acts the executing device asks
  `POST /v1/device/mailboxes/{id}/write-use` with the session and the operation.
  The hub checks the session as for a vault
  item (E-62), that the operation is a writing one of that session executed by the asking device, the release mirror
  and the owner's access to the workgroup (`workgroup`), and decision 13 (`owner`): a mailbox is **personal** by
  default - the owner's credential record, a personal connection under E-72 point 1B - and serves only the owner's own
  tasks in a workgroup of the owner's private organization where the owner alone writes (the rule of a personal vault
  item, `vault.store.owner_only`); the owner marks a **business** mailbox (`PUT /v1/mailboxes/{id}/write`,
  `business`), which serves every task of a workgroup it is released to, as ADR-099 releases it.
  The device keeps its
  zero-trust check of the sealed release (ADR-099 section 3).
  Every local precondition - an SMTP server in the record,
  a mail a header accepts and UTF-8 can encode (the formal checks refuse every character that ends a line in the
  subject and a lone surrogate in subject or body, `params_invalid`) - is checked
  before the hub is asked, so a send that could never leave is never held for the owner.
  **Devices of an
  organization** execute the three operations themselves with the mailbox credential under the recorded exception of
  ADR-538 section 6 until D-538-1, as for `mail.find` and `web.request` (ADR-101); the hub decides their uses alike.
- **Confirmation per message (decision 8, E-11).**
  An optional setting per mailbox (`confirm`, off by default).
  With it
  on, the hub holds every `mail.send` (`held_until` in its answer) for at most 15 minutes - the
  hold of an operation that waits for the task owner's GitHub connection (KOR-25) -; the executor sends nothing until
  the hub allows it and asks again after the seconds the hub names in its answer (`retry_after_seconds`, 5; rule E-76:
  the schedule is the hub's, an answer without it is `decision_missing`).
  A hold belongs to one operation **and one
  mailbox**: an operation that asks for a second mailbox (a name chosen again on a retry) is held there anew, and only
  that mailbox's owner sees and decides it - no owner's confirmation lets another mailbox send.
  **One hold for both
  stages** (Review 1 of #967, REVIEW.md "Use what already exists"): the held `mail.send` lives in stage S2b's hold of
  `telegram.send` (`hub.vault_send`, widened by hub migration `20261212090949_hold_subjects` with the hold's
  **subject** - `vault_item` or `mailbox` - so a hold is keyed by operation and subject; `agent_hub.vault.hold` keeps
  the 15 minutes and the 5 seconds for both).
  The owner lists the held mails with the held Telegram messages while
  their operation is still open (`GET /v1/me/vault-confirmations`, each naming its subject; the agent tool opens the
  message from the operation's sealed parameters, `vault held`) and confirms or declines one through the same path
  (`PUT /v1/vault/items/{id}/confirmations/{operation}` with the mailbox as `{id}`, `vault decide`); the device reads
  the hub's answer with the one reading of a hold (`agent_runner.operations.hold`).
  The setting `confirm` of
  `PUT /v1/mailboxes/{id}/write` has the semantics of `PUT /v1/vault/items/{id}/send`: every later send waits for the
  user who switched it on, for a mailbox always its owner.
  Declined is `declined`, not decided in time `unconfirmed`.
  The session's call answers `pending` meanwhile, and the harness rules tell it to tell the person and not to request
  it again.
  Two first asks of one send at once wait on one lock per subject (`hold.lock`, the lock of S2b's rate
  bound), so the second finds the first one's hold.
  **Residual of a rollback**: a hub rolled back to the release
  before this stage after the migration ran keeps the widened table; its `GET /v1/me/vault-confirmations` would list a
  held mail with an `item_id` that names no item (it reads `item_id`, which a mail's hold leaves null, and knows no
  subject), and its decision path would not find it; that release has no `mail.send` either - such a hold runs out
  after its 15 minutes as `unconfirmed`, nothing is sent; the rows stay and serve again after the roll forward.
  A send
  held before is answered from its hold whatever `confirm` says now (as S2b's `telegram.decide`): switching the
  confirmation off decides only whether a later first ask is held, never releases a held, declined or expired send
  (Review 2 of #967).
- **Addresses** (Review 2 of #967).
  An address is an addr-spec whose local part is an RFC 5322 dot-atom without `=?`
  (the start of an RFC 2047 encoded word, which a header parser would decode into a display name or other addresses),
  in the contract and the formal checks alike; the writer builds every address header from `email.headerregistry`
  `Address` objects of the addr-specs, never by parsing text.
- **Residual: the SMTP host is not checked against the public-address rule** of a web request.
  The device connects
  to the `smtp_host` of the owner's sealed record as it connects to the record's IMAP host for `mail.find`
  ([ADR-099](099-mailboxes-read-by-the-platform.md), the password path): only the owner sets either, and the central
  executor's network rules bound where it reaches.
  Checking both hosts like `web.request` is its own change.
- **Failures.**
  A server that cannot be reached (no connection) or refuses the sign-in (also one that offers none)
  ends with a sentence that says nothing was sent or stored; only a server that stops answering after the request left
  ends with "may have been sent/stored", never retried, and so does a send or draft found running after a restart.
- **Audit without content.**
  `mail.write` (outbox: operation, owner, draft/send/label, number of recipients, outcome),
  `mail.use` (the hub's decision, a held send once), `mail.settings` and `mail.confirm` - never an address, subject,
  body, flag or folder.
- **Deviations.** (1) Not `human.approval`: its question is sealed by the guest and answered into the session, so the
  hub could neither tie the answer to the one operation nor hold the operation itself; the hold of the hub does that job
  (the same reasoning as S1d's confirmation). (2) No in-app notification of a held send in S2a: the session tells the
  person in its chat and the agent tool lists the held sends; a notification kind and the web's confirm control are the
  next step of the web client. (3) The settings `business` and `confirm` are plaintext metadata the hub decides with (E-76),
  like the release mirror; a hub that lies could mark a mailbox business, but only within the workgroups the sealed
  release names, which the device checks.

### 9. Stage S2b: the owner's Telegram account (built 2026-12-11)

Rows 2d and 2e, decisions 8 and 13.
(Section 8 is stage S2a's, writing mail, built in its own pull request; S2c follows.)

- **Credential: a vault item of the new kind `telegram_account`** (decision 2, stage S1).
  A user's Telegram account is
  served only by the MTProto API (the bot API of [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md) reaches
  only the chats of a bot): the item holds the app's `api_id` and `api_hash` (registered once at my.telegram.org) and
  a signed-in session in the StringSession form of the pinned client.
  The owner signs in once on the own computer with
  the agent tool (`agent-platform vault telegram`: phone number, the code Telegram sends, the two-step password where
  the account has one), never in a session and never on a platform device; the tool seals the fields like `vault add`.
  The orchestrator's Telegram channel (ADR-706, [ADR-835](835-telegram-voice-messages-and-files.md)) is unchanged: it
  stays the bot's, and this stage reuses none of its code, because the bot API and an account session are different
  protocols.
- **Library.**
  Telethon, the maintained pure-Python MTProto client (its dependencies pyaes and rsa are pure Python),
  pinned exactly in `pyproject.toml` (`telethon==1.46.0`, layer 233); the hub does not import it, the runner's formal
  checks and the agent tool's other commands do not either (`agent_runner.vaultuse.telegramform`).
  The sign-in is a program of its own (`python -m agent_platform.telegramlogin`), which `agent-platform vault
  telegram` starts on the owner's computer; no entry point of the tool imports it, so the tool in a VM image keeps
  only the wheels key-model.md KM-37 names (`cryptography`, `httpx` and their dependencies), and a session refuses
  the command anyway.
- **Operations.**
  `telegram.find` (class `read`: without `chat` the newest dialogs; with `chat` - `me`, `@username` or
  a chat's ID - its newest messages, older than `before_id`, containing `query`, at most 50) and `telegram.send` (class
  `write`: one plain-text message, no formatting, no link preview, no media, optionally a reply; at most 4096 UTF-16
  code units).
  No dedupe fields; a session gives `telegram.send` an `idempotency_key`.
  Routed as credential types to
  the central executor (rule E-62) and executed there by `agent_runner.vaultuse.executors`, like `web.request`.
- **The hub decides each use** (rule E-76, `agent_hub.vault.telegram`).
  The executing device asks
  `POST /v1/device/vault/items/{id}/use` with the tool `telegram`, the session and the operation; the hub checks what
  every vault use needs (E-62, the collection's key, revoked, expired, the policy's workgroups, tasks and tools, the
  kind) and that the operation is a `telegram.find` or `telegram.send` of that session executed by the asking device.
  **Decision 13**: an item of the owner's personal collection serves only the owner's own tasks in a workgroup of the
  owner's private organization where the owner alone writes - the rule every personal item already has
  (`vault.store.owner_only`, checked again at each use), released there through the item's policy.
  A business account
  lives in a workgroup's or organization's collection and serves where its policy says, as every such item (section
  3); the platform does not tell a person's account from a business one, the collection does.
  **Rate**: at most ten new
  sends with one item a minute (`rate`, `limit_exceeded`), so a session in a loop cannot message people as the owner
  without end; Telegram's flood limits come on top.
- **Confirmation per message (decision 8, E-11).**
  An optional setting per item, off by default
  (`PUT /v1/vault/items/{id}/send`, `agent-platform vault send --confirm`): with it on, the hub holds every
  `telegram.send` with the item (`hub.vault_send`, keyed by operation and item) for at most 15 minutes, for the user
  who switched it on; the device sends nothing and asks again after the seconds the hub names
  (`retry_after_seconds`, rule E-76; an answer without them is `decision_missing`).
  The user lists the held sends with
  their chat and text (`GET /v1/me/vault-confirmations`; the agent tool opens the message from the operation's sealed
  parameters, `vault held`) and confirms or declines one (`vault decide`); declined is `declined`, not decided in time
  `unconfirmed`.
  The session's call answers `pending` meanwhile; the harness rules tell it to tell the person and not to
  request it again.
- **Where it runs, and its addresses** (Review 1 of #991).
  Only the central executor runs the two operations: the
  client library is imported only when one runs, so a device without it (the macOS package of an own device carries
  none) loads every other executor and fails a Telegram operation visibly.
  Every connection of the client checks its
  address with the public-address rule of a web request, not only the session's stored one, and the client never moves
  to another data centre (a `USER_MIGRATE` ends the operation): an address of Telegram's own configuration is never
  reached; no client shares its configuration with another.
- **Failures.**
  The item is opened and checked at the hub's first answer, before a hold is waited for, so a send that
  could never leave (an item of another form, a session whose address is not a public internet address) fails at once.
  A failure before the message left (no connection, the session refused, the chat unknown) says that nothing was sent;
  every end of the connection after the request left (a reset, a clean close, a time that ran out, a transport error
  code such as -404, -429 or -444), Telegram's own failure (500, `-503`) and any other failure of the client that is no
  refusal of Telegram say it may have been sent and are never retried, and a
  `telegram.send` found running after a restart ends without a retry (`pipeline.INTERRUPTED_TEXTS`).
- **Audit without content.**
  `vault.use` (the hub's decision with the operation; a held send once), `vault.telegram`
  (outbox: operation, scope, find or send, the number of chats or messages, outcome), `vault.send` and
  `vault.decision` - never a chat, a name, a username, a phone number or a text.
- **Deviations.** (1) Not `human.approval`: the same reason as S1d and S2a - its question is sealed by the guest and
  answered into the session, so the hub could neither tie the answer to the one operation nor hold the operation
  itself; the hold of the hub does that job. (2) No in-app notification of a held send and no confirm control in the web
  client in S2b: the session tells the person in its chat and the agent tool lists and decides the held sends; a
  notification kind and the web's control are the next step of the web client, together with S2a's. (3) Personal or
  business is the item's collection, not a switch of its own as S2a's `business` of a mailbox: a mailbox credential
  record has no collection, a vault item has one (ADR-101 decision 1), and the policy already names the workgroups.
  (4) Telegram's own errors are named by their code (for example `CHAT_WRITE_FORBIDDEN`) in the failure's sentence - a
  code of Telegram's closed list, never content.

## Consequences

- Each stage of section 6 is its own pull request, built in that order with the laptop bridge last; section 6 names the
  answers each stage builds on.
- Not reachable even with every change: own hooks and status line and the bypass mode inside a session (sandbox), the
  staff password manager (by design), the hardware key itself, and any laptop action while the laptop is off.
- Private content on platform devices is readable by the operator of the platform devices; by decision 1 private
  content runs on the owner's own device, and on platform devices only private work the owner does not mind the operator
  reading.
- The owner's earlier rule ("private matters never on agent.dfx.swiss") is replaced by the rule of 2026-12-10,
  [E-74](../KONZEPT.md#e-74); the amendments of E-32, E-50, E-37 and E-08 named in the status are noted at those
  entries, and E-38 (ADR-101) is commissioned.

## Alternatives considered

- **Remote control of the local session** (the owner's option b).
  Rejected by the owner's choice; it would also need the
  laptop on for every step and keep the credentials on the laptop, against E-50.
- **Lifting the session sandbox** (bash, own MCP servers, own hooks in the session).
  Rejected: every session of every
  organization relies on the two layers of ADR-008 and the attack suite; the work VM gives the same execution with
  isolation.
- **Copying the keychain and the decrypted secrets into the platform.**
  Rejected: the laptop copies stay valid, and the
  secrets under the hardware key were meant never to exist elsewhere; re-issuing is the clean way.
- **Standing permissions of the bridge kept by the hub.**
  Rejected: then the hub or the central executor could open
  the owner's computer; the gate stays with the owner on the laptop.
- **A generic proxy for any MCP server in the work VM.**
  Deferred: it would need the credential in the work VM for every
  server; dedicated operations (section 2) keep credentials central.
  It can be a later decision.

## Addendum 2026-12-12: the hub stores no content of the bridge or of `web.request`

The owner's decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git" (ADR-111 addendum 2026-12-12).

- **Stage S4a.**
  The `operation.params` event of `host.exec` and `host.file` holds the stored form: the command's
  program name with the whole command's size, SHA-256 and line count, the sizes and SHA-256 of a standard input and of a content to
  write.
  The session's device sends the whole parameters, sealed under the workgroup key and signed by the device
  (kind `host.params`), with the first ask of an attempt (`POST /v1/device/host/request`, `params`); the hub keeps them
  in its memory only (`agent_hub.hostbridge.relay`, at most 20 minutes) and hands them to the bridge with the request
  of its poll.
  The bridge opens them as the session device's and runs them only when their stored form is the
  `params` of the sealed event, so the hub's admission and the event's age stay binding.
  The bridge's sealed answer is
  held in the hub's memory until the device takes it; `hub.host_request.sealed` is no longer written.
  A bridge that
  polls without `relay: true` (older than this addendum, it would run the stored form) gets no request, the request
  ends `outdated`; a runner that sends no parameters is refused (`upstream_error`).
  A restart of the hub loses what it
  held: a waiting request ends `params_lost` (nothing ran), an answered one `answer_lost` (it ran) - except a row
  answered before this addendum, whose `sealed` answer (kept, E-66) is still delivered.
  The
  `operation.result` event holds the output's sizes and SHA-256, never the output or a content read.
- **Stage S1b.**
  The `operation.params` event of `web.request` holds the body's size and SHA-256, its
  `operation.result` event status, headers, `body_bytes` and the SHA-256 of the body instead of the body.
