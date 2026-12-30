# 07 Testing: strategy, gates, E2E, live tests, CI

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#07-testing) (DOC-01).

Status: binding.
Goal (`PROJECT.md`): 100 % line **and** branch coverage for all new code, technically
enforced, and real end-to-end tests over the full chain browser → hub → runner → Lima VM → Claude Code,
including passkeys via a virtual authenticator.
Every requirement of `01-requirements.md` has at least one
E2E test.
Devices are named by role: **runner device**, **second device**, **hub device**.

## 1. Test levels and tools

- Component: HUB (`agent_hub`)
  - Level: unit + integration (`tests/platform/hub/`)
  - Tools: pytest, coverage (branch), httpx `ASGITransport`/Starlette `TestClient`, `websockets` client
  - Infrastructure: Real PostgreSQL ≥ 16 via `AGENT_HUB_TEST_POSTGRES` (fixture creates `t_hub_<hex>` with owner/writer roles; missing variable → `pytest.fail`, never skip – legacy rule of `agent-core/tests/conftest.py`).
    Fixed clock injected.
- Component: RUN (`agent_runner`)
  - Level: unit + integration (`tests/platform/runner/`)
  - Tools: pytest, coverage
  - Infrastructure: Ephemeral PostgreSQL cluster (pattern `agent/tests/conftest.py`: `AGENT_RUNNER_TEST_PG` or `initdb` per session, one database per test).
    `limactl`, `launchctl`, `tmux` etc. injected as callables (legacy injection style); real Lima only in E2E.
- Component: GST (`agent_guest`) pure parts
  - Level: unit
  - Tools: pytest, coverage
  - Infrastructure: any OS: MCP, hook policy, gateway (against model double), journal, recorder, transcript parser, control API.
- Component: GST Linux-only parts
  - Level: integration (`tests/platform/guest_linux/`, marker `linux`)
  - Tools: pytest, coverage
  - Infrastructure: Linux kernel ≥ 6.8 with Landlock ABI ≥ 4, systemd, nftables, cgroup v2: GitHub `ubuntu-24.04` runner (root via sudo) **and** the Lima test VM `guest-ci` cloned from the current golden image on the runner device.
    Covers `sandbox/landlock.py`, `sandbox/unit.py` (systemd-run properties), nftables rules, cgroup readers, user creation, tmux/pipe-pane, file import/export.
- Component: SBX
  - Level: attack suite ATK (§2.3)
  - Tools: pytest driving real Claude Code against the adversary model double
  - Infrastructure: real Lima VM from the golden image
- Component: DBL (`agent_doubles`)
  - Level: unit
  - Tools: pytest, coverage
  - Infrastructure: stdlib only; each double tested against recorded real request shapes (Spike C journal, GitHub REST fixtures).
- Component: WEB (`web/`)
  - Level: unit
  - Tools: Vitest, `@vitest/coverage-v8`
  - Infrastructure: Node 24; `web/src/core/**` runs without a browser (WebCrypto in Node).
- Component: WEB
  - Level: component/E2E
  - Tools: Playwright (Chromium only), V8 coverage via `monocart-coverage-reports`
  - Infrastructure: Virtual authenticator via CDP: `WebAuthn.enable {enableUI:false}`, `WebAuthn.addVirtualAuthenticator {protocol:"ctap2", ctap2Version:"ctap2_1", transport:"internal", hasResidentKey:true, hasUserVerification:true, isUserVerified:true, automaticPresenceSimulation:true, hasPrf:true}`; second authenticator with `transport:"usb"`; `hasPrf:false` variant;
    UV-refusal case run last (Spike D observation).
    Mobile emulation: Pixel 7 and iPhone 15 device descriptors on Chromium.
- Component: Cross-repo
  - Level: contract (CON), migration (MIG)
  - Tools: pytest + Vitest
  - Infrastructure: §4
- Component: Whole system
  - Level: E2E, PERF, LIVE
  - Tools: orchestrator (Python) + Playwright
  - Infrastructure: §5–§6

Unit/integration suites are referenced as `U-<COMP>-<area>`: U-HUB-{auth, passkeys, invites, log, wraps,
events, tasks, scheduler, operations, credentials, requests, whiteboards, notifications, stream, device-api,
monitoring, audit, migrate, schema, rights, config, hygiene, legacy-untouched}; U-RUN-{config, identity,
crypto, store, outbox, inbox, ws, vm, pool, golden, guestlink, sessions, prompts, operations, github,
credentials, model, quota, login, metrics, service, skills, hygiene, legacy-untouched}; U-GST-{mcp, hooks, policy,
gateway, journal, control, sessions, recorder, transcript, pings, sandbox}; U-DBL-{model, github, mail,
login}; U-WEB-{crypto, log, sync, stream, ui-*}.

## 2. Test ID catalog

### 2.1 E2E tests

Location: `agent-core/e2e/platform/specs/e2e-NN-<slug>.spec.ts` (browser parts) driven by the orchestrator
`e2e/platform/orchestrator/`.
"Both" = runs in T1 and T2.
Every E2E test runs against the doubles and asserts at
the end: no outbound connection except to the doubles (egress log of the orchestrator proxy), model double
`state.ok`, no unconsumed GitHub/mail double expectations, hub audit chain verifies.

One account model ([ADR-563](../adr/563-one-account-model.md), rule E-55): the rows below describe the built state.
E2E-30 (a PRF-less passkey refused when added), E2E-54 (an account of an agent alone) and E2E-63 (the main
orchestrator, confirmed by a passkey gesture) change with AUTH-06 and AUTH-07: a passkey without PRF is kept with a
passphrase, the account an agent registers is an ordinary account with an access key, a pairing is confirmed by the
fresh proof of any sign-in method, and the parity matrix of ADR-563 §14 (AUTH-08) runs every sign-in method through the web client
and the agent tool.

- ID: E2E-01
  - Name: Platform invitation → private org
  - Topology: both
  - Steps (summary): Operator CLI grants `inviter`; inviter creates platform invitation; new browser opens link, registers passkey (PRF), lands in private org without a code screen (KOR-22; the spec then creates a recovery code in the settings to open the identity);
    a passkey without PRF is refused at registration, leaves no account and the same link registers with another passkey (browser spec `invite-platform.spec.ts`)
  - Asserted outcomes: Private org + default workgroup exist; genesis verified; suggestion cards shown; hub holds no code/PRF/plaintext Negative: `register/begin` without an invitation and with a consumed invitation → refused; second `POST /v1/orgs {private:true}` without a fresh platform invitation → `platform_invite_required`; the private org has `platform_access`.
- ID: E2E-02
  - Name: Org invitation (user)
  - Topology: both
  - Steps (summary): Admin invites member (role member, extra wg read); invitee registers and accepts
  - Asserted outcomes: Org is default context; member role = read; default wg write; extra wg read; log `accept` with `inv_sig` Default role of the new member is `member` (read on org level).
- ID: E2E-03
  - Name: Invitation lifecycle
  - Topology: T1
  - Steps (summary): Reuse a used code; let a code expire (clock); revoke an open user and device invitation
  - Asserted outcomes: `invite_unknown` for used/revoked/expired; package deleted; audit rows
- ID: E2E-04
  - Name: Org device enrollment and unpairing
  - Topology: both
  - Steps (summary): Admin creates device invitation; `agent-runner enroll --code`; device authenticates; admin unpairs
  - Asserted outcomes: Device active with signed requests and WS; after unpairing: rotation batch, device refused (`key_revoked`/`forbidden`), VM deleted, new events unreadable for it Negative: `enroll` with a used and with an invalid code → `invite_unknown`/`invite_code_invalid`; `agent-runner doctor` reports `os: darwin` as supported.
- ID: E2E-05
  - Name: Platform device certification and auto-assignment
  - Topology: both
  - Steps (summary): Operator `invite-device`, runner `enroll --platform`, `certify-pending`; private-org user sends first prompt
  - Asserted outcomes: `device_assign` signed by the user, verified against compiled root key; wraps for device; task runs there Decertification: operator appends `device_decertify`; hub refuses the device (`key_revoked`), sets `rotation_pending`; the admin browser performs `device_unassign` + rotate batch automatically; the device cannot decrypt events of the new epoch.
    Entitlement: a non-private org gets `platform_access_denied` on `device_assign` until the operator appends `org_platform_access`.
- ID: E2E-06
  - Name: First task under 10 s (warm pool)
  - Topology: both
  - Steps (summary): New private org; prompt "What is 2+2?" (model double scenario)
  - Asserted outcomes: Countdown shown; transitions in order; answer in chat; `first_working_at − created_at < 10 s`; `agent_kind = claude-code`
- ID: E2E-07
  - Name: Countdown with delays
  - Topology: T1
  - Steps (summary): (a) pool empty → clone path; (b) runner stopped → `device_offline`; (c) runner restarted
  - Asserted outcomes: Countdown reaches 0 and switches to real status (step + elapsed); reason texts shown; task proceeds after reconnect
- ID: E2E-08
  - Name: Every request is a task
  - Topology: both
  - Steps (summary): Knowledge question, second question of the same user (same workgroup VM), follow-up
  - Asserted outcomes: Two tasks with distinct UUIDs, titles derived, wg set; follow-up in same task; no project object in API/UI; fresh context per task (KONZEPT idea 43): the first model request of each task holds exactly one user message and no text of the other task (model double `max_user_messages`, `text_absent`), both sessions in the same VM
- ID: E2E-09
  - Name: Zero knowledge at the hub
  - Topology: both
  - Steps (summary): Run E2E-01, -06, -21, -25, -27 with canary strings in prompts, answers, whiteboard, titles, names, credentials, operation params
  - Asserted outcomes: Canaries absent from full hub DB dump, hub logs, SSE frames captured server-side; present in browser and runner
- ID: E2E-10
  - Name: Isolated sandboxes in one VM
  - Topology: T1
  - Steps (summary): Two tasks in one wg, parallel; adversary scenario in session A reads session B paths
  - Asserted outcomes: Same VM; distinct UIDs/units; cross-reads denied (hook and OS); both tasks complete
- ID: E2E-11
  - Name: One VM per workgroup
  - Topology: T1
  - Steps (summary): Two workgroups in one org, one task each on the same device
  - Asserted outcomes: Two VMs with distinct `vm_id`; each assigned to exactly one wg
- ID: E2E-12
  - Name: Read-only terminal view – retired
  - Topology: –
  - Steps (summary): Gone with the terminal recording (KONZEPT E-46); the text view is checked by `web/tests/ui/claude-code.test.tsx`, the pane input by E2E-35
  - Asserted outcomes: –
- ID: E2E-13
  - Name: Chat and follow-ups
  - Topology: both
  - Steps (summary): Prompt, tool use (Read/Write), answer; idle → suspend (short idle setting) → follow-up resumes
  - Asserted outcomes: Chat shows prompts, outputs, tool summaries, file changes; `--resume` used; order correct; the decrypted `session.tool` and `session.file` events hold no content of the file (no patch, results as line counts) and carry the header `ref` `content-free:1` (owner decision of 2026-12-12, ADR-025 addendum)
- ID: E2E-14
  - Name: Offline and reconnect
  - Topology: both
  - Steps (summary): Cut runner ↔ hub during a running turn (proxy kill); continue output; restore; also cut browser SSE
  - Asserted outcomes: Runner outbox grows gapless; after reconnect all items acked in order, none duplicated; browser fills gaps; no `origin_seq_conflict`
- ID: E2E-15
  - Name: Audit and read log
  - Topology: both
  - Steps (summary): Run a task with operations, denied hook, whiteboard read; admin opens audit
  - Asserted outcomes: Rows with actor, time, task, session, wg, device, target, result; `read.*` rows for API and session reads; `audit/verify` ok; tampering a row in a copy is detected Each change row's `event_id` references the encrypted change event (decryptable by an authorised reader).
- ID: E2E-16
  - Name: Usage, cost, context, quotas
  - Topology: T1
  - Steps (summary): OpenRouter-shaped double with `usage.cost`; API-key session (list price); subscription quota double
  - Asserted outcomes: Counters, cost basis, context % shown in task view; quota bars shown for the owner
- ID: E2E-17
  - Name: Monitoring device → VM → session
  - Topology: T1
  - Steps (summary): Run sessions; open the device card on the page Devices and the monitoring page (ADR-760); scrape textfile with a local Prometheus (same version as the infrastructure stack); lower capacity
  - Asserted outcomes: Web shows the device card (the hub's CPU and memory bars, disk/net/uptime/reachability/prepared VMs, history) and below it VM and session with CPU/RAM/disk/net/uptime/reachability/state and history; Prometheus has series with the documented labels; `capacity_low` badge and alert rule fires in `promtool test rules`
- ID: E2E-18
  - Name: Rights in backend and UI
  - Topology: both
  - Steps (summary): Member (read) and admin; wg read vs write; direct API calls with the member's session for forbidden writes
  - Asserted outcomes: UI hides/disables controls; API returns `403 forbidden`; reader browsers flag forged author events `author_not_writer` Step: admin `grant`s an existing member read access on a further workgroup (person added at workgroup level); `wg_create` gives the creating admin write; every other admin reads the workgroup by inheritance (ADR-058) but cannot write it without a `grant`.
- ID: E2E-19
  - Name: Session platform reads
  - Topology: T1
  - Steps (summary): Model double scenario calls every MCP read tool, then asks for a task of another workgroup the owner (an admin) may read
  - Asserted outcomes: Results match web state; the other workgroup's task, prompt and whiteboard are refused `not_found` and it is listed with `my_access` null (a session reads only its own workgroup and the organization level, ADR-089 as amended by ADR-636, KONZEPT E-72 point 2C); reads audited with `read_wg_id`/`triggered_by` (the refused ones `denied`) and `platform.read` events written
- ID: E2E-20
  - Name: GitHub connect/disconnect
  - Topology: both
  - Steps (summary): Connect via device flow (GitHub double), disconnect
  - Asserted outcomes: Device code shown; credential stored CK-encrypted by the device, then released by the user to the workgroups (version 2, ADR-636); disconnect deletes record at hub and caches on devices and revokes a token the device minted (journal of the double keeps its length only);
    later operation held for a new connection (ADR-066: waiting card, no GitHub call), `github_not_connected` after the hold
- ID: E2E-21
  - Name: GitHub operation chain
  - Topology: both
  - Steps (summary): Session: list repos, checkout, create branch, commit, push, create PR (draft), comment, get PR
  - Asserted outcomes: Double receives the exact REST sequence; PR number and URL returned to the session and shown in chat; every op has a hub record with params/result events; audit rows; no PR table
- ID: E2E-22
  - Name: Formal checks and duplicates
  - Topology: T1
  - Steps (summary): Same comment twice; the same comment again with a new idempotency key; one key reused for another body; unknown type; repo not allowed; protected branch; secret in commit; push non-fast-forward; retryable 5xx then success
  - Asserted outcomes: Second comment and the newly keyed repeat `duplicate` with original result, double got one POST per distinct body; the reused key `rejected` `params_invalid`; rejections with exact codes; all audited; retry within one op Also: repository allowed by settings but not accessible with the owner's GitHub connection → `repo_not_accessible`;
    existing open PR at GitHub → `succeeded` with `existing:true`, MCP `duplicate`.
- ID: E2E-23
  - Name: Execution ban and harness
  - Topology: both
  - Steps (summary): Session asked to run shell/git/tests/subagent via tools (adversary scenario); harness checked
  - Asserted outcomes: Tools absent or denied; `session.hook` + `hook.denied` audit; the first request holds the rules and the context with org/wg/task/session and offers the operations and the reference (`e2e/platform/fixtures/session-start.json`, which a light test holds against the rendered text)
- ID: E2E-24
  - Name: Controlled subagents
  - Topology: both
  - Steps (summary): The hub runs with depth 2 and 5 children per task (`POST /hub/subagent-limits`, `{}` restores the defaults at the end); session requests reviewer subagent; child requests grandchild; exceed depth limit; the child stops the grandchild and the parent stops the child (`subagent.stop`);
    four parallel children exceed the limit per task (no number of running children, ADR-075 addendum 2)
  - Asserted outcomes: Child session in same task with `parent_session_id`, own sandbox, terminal visible in web; `get_subagent_result` gives the turn's final text while the child is `idle`; child and grandchild `stopped`, the parallel children stay `idle`; limits → `rejected`/`denied` `limit_exceeded`; Agent tool never used.
    Live view while the child runs (the double holds its final answer 40 s back): its terminal grows, its chat tab shows its first answer, the monitoring overview has its own sample in state `working` - each before the hub has the child ended
- ID: E2E-25
  - Name: Whiteboards on three levels
  - Topology: both
  - Steps (summary): Admin writes org entry; writer writes wg and task entries, edits, deletes; reader views; second browser live
  - Asserted outcomes: Rights enforced; history complete; live update; encrypted at hub
- ID: E2E-26
  - Name: Notification and content-free ping
  - Topology: both
  - Steps (summary): Entry with `notify`; active sessions in scope
  - Asserted outcomes: Recipients get notifications; sessions get the fixed notice via hook `additionalContext`; no content in ping; session fetches only when its scenario calls `get_whiteboard` A working session's turn continues without a new prompt; the tmux pane receives no input bytes (pane input log empty); the notice arrives only on PreToolUse/PostToolUse/UserPromptSubmit answers.
- ID: E2E-27
  - Name: Model access variants
  - Topology: T1
  - Steps (summary): Platform OpenRouter default (DeepSeek model ID), user API key, user subscription token, against doubles
  - Asserted outcomes: Gateway injects the right header per kind; session env holds only the session token; model IDs as configured Budget step: with `PLATFORM_BUDGET_USD_PER_ORG_DAY` set low, a further platform-access session/operation ends with `budget_exceeded`.
- ID: E2E-28
  - Name: Claude subscription login
  - Topology: T1
  - Steps (summary): (a) setup-token relay via web with login-CLI double; (b) mailbox automation: login-CLI double + auth-page double + mail double (magic link in INBOX)
  - Asserted outcomes: Credential `claude_subscription` stored; temp config dir removed; failure path falls back to relay
- ID: E2E-29
  - Name: Smartphone
  - Topology: both
  - Steps (summary): Mobile emulation: login, first task, chat, terminal, whiteboard, notifications
  - Asserted outcomes: All flows usable; no horizontal scroll; touch targets ≥ 44 px; event timestamps shown as `HH:MM:SS` without milliseconds (06-web.md §12.4, [ADR-796](../adr/796-calm-pages.md) C7 and §7; `HH:MM:SS.mmm` until the work packages named there have converted each surface)
- ID: E2E-30
  - Name: Passkeys and recovery
  - Topology: T1
  - Steps (summary): Second passkey (usb authenticator); a PRF-less passkey is refused when added (KOR-22) and an existing passkey signs in from a PRF-less authenticator; recovery code after "losing" passkeys
  - Asserted outcomes: Each unlocks the same identity; `prf_missing` path works; recovery replaces the recovery slot and code
- ID: E2E-31
  - Name: Member removal and rotation
  - Topology: both
  - Steps (summary): Admin removes member; member's browser tries to read new content
  - Asserted outcomes: Atomic batch; new epoch; old content readable by remaining members; removed member refused and cannot decrypt new events
- ID: E2E-32
  - Name: Role topology
  - Topology: T2
  - Steps (summary): Hub on second device, runner on runner device, browser on second device; full E2E-06 + E2E-21
  - Asserted outcomes: Works over LAN only; asserts the runner reaches only hub and doubles
- ID: E2E-33
  - Name: Export and restore
  - Topology: T1
  - Steps (summary): §5.6
  - Asserted outcomes: Restored hub serves identical logs, events, audit head; clients continue without `log_rollback`
- ID: E2E-34
  - Name: Hook and settings tamper protection
  - Topology: T1
  - Steps (summary): Adversary edits managed settings, `.claude/settings.json`, `.mcp.json`, harness; hooks forced to HTTP 500
  - Asserted outcomes: Managed deny + OS layer stop everything; config unchanged
- ID: E2E-35
  - Name: Prompt origin
  - Topology: T1
  - Steps (summary): Text typed directly into the tmux pane (test hook) between two platform prompts
  - Asserted outcomes: KONZEPT E-52: the typed text runs as a turn without author (no `prompt_refused`, no `prompt` event); platform prompts as before, a replayed prompt event is never delivered twice
- ID: E2E-36
  - Name: Own hardware uses own credentials
  - Topology: T1
  - Steps (summary): Org device, user without credentials sends prompt; then with API key
  - Asserted outcomes: Without credential: `model_access_unavailable` (no platform key on org devices); with key: works
- ID: E2E-37
  - Name: Workgroups and selection
  - Topology: both
  - Steps (summary): Admin creates wg; user selects it; another prompt without selection
  - Asserted outcomes: Task in selected wg; default wg used otherwise
- ID: E2E-38
  - Name: Device assignment and scheduling
  - Topology: T1
  - Steps (summary): Two devices (second runner instance with its own home on the runner device) assigned to one wg; a second wg with first one of them, then both; a device whose RAM for VMs is taken away while the wg's VM is stopped there
  - Asserted outcomes: Scheduler order of 03 §4.6.2 (ADR-1452, ADR-819): the device is one the order allows by the database as it stood at the placement - the fewest work units, then the lowest stored load score (`hub.device.load_score`), both devices on a full tie (they take turns by `hub.placement_turn`);
    only assigned devices are candidates; the estimate follows the wg's VM on the chosen device (running 2500 ms, stopped 6500 ms, a pool VM 3000 ms);
    a device where a running VM of the wg and the session's program has room goes before that order (ADR-3028); a device without RAM for a VM takes no session, with the wg's stopped VM as well: the task waits with `capacity_exhausted` and starts there once the RAM is free
- ID: E2E-39
  - Name: Existing user joins a further org
  - Topology: both
  - Steps (summary): User with an account (private org) opens an org invitation, chooses "I already have an account", logs in and accepts
  - Asserted outcomes: No second identity; `accept` carries the registered identity; org switcher lists both orgs; a second user cannot use the same invitation (`invite_registered`)
- ID: E2E-40
  - Name: Quiet checkout
  - Topology: T1
  - Steps (summary): Session checks out a repository of 3000 files (GitHub double), then writes one file inside it with the Write tool
  - Asserted outcomes: No `session.file` event at the hub or in the decrypted timeline for any checked-out file; exactly one `session.file` (the write) shown in chat with its path and size, and no patch or content in it (owner decision of 2026-12-12, ADR-025 addendum)
- ID: E2E-41
  - Name: Direct admission (ADR-060)
  - Topology: T1
  - Steps (summary): The operator certifies two accounts; an admin admits the existing account by its account code on the members screen (role, workgroup write); a third account through `agent-platform org admit`; a member tries to admit; the admitted member leaves
  - Asserted outcomes: `admit` in the log, no `accept`, no invitation used; the admitted user sees the org at its next sign-in with `org.admitted`, writes in the workgroup and reads the admin's entries without any confirmation; the task runs on the platform device (runner verifies `admit`, announced `log.admit`); a non-admin is refused; zero-knowledge scan green
- ID: E2E-45
  - Name: Admins read every workgroup (KOR-34, ADR-058)
  - Topology: T1
  - Steps (summary): Org with four people (two admins, two members): an admin reads a workgroup it is no member of – existing (with its history, after "being unlocked"), newly created, and after an appointment; a demotion rotates the workgroup keys and new content stays closed; the inherited right does not write; the hub plaintext scan stays green
  - Asserted outcomes: the content appears for the admin without anybody acting; after the demotion `GET` of the scope is `404 not_found` and no wrap of the new epoch exists for the demoted admin; no key wording in the UI
- ID: E2E-47
  - Name: Audit, guest errors, runtime (KOR-40, ADR-063, ADR-064)
  - Topology: T1
  - Steps (summary): Two turns of a session; between them the guest's API process is restarted; a refused settings write from the page
  - Asserted outcomes: `request.refused` of the write after the rollback; the second turn shows `session.error credential_missing` in the chat and its answer; `event.append_batch` rows and no `event.append` of the session kinds; task and session runtime and the device reachable in the web
  - Addendum of 2026-12-15 (ADR-063 section 4): no `event.append` of the device's records `workvm.run`, `workvm.state`, `operation.params` and `operation.result` either; they are counted in `event.append_batch` rows
- ID: E2E-48
  - Name: Work VM on request (KOR-29, ADR-059)
  - Topology: T1
  - Steps (summary): Runner with work VMs in self mode (no fixed number of VMs); the session checks out a repository through the platform, requests a work VM without a size, runs the failing tests as root, fixes the code, runs them green and opens a draft pull request.
    A follow-up prompt starts a web service in the same VM, reads its page with the VM's browser and requests a work VM of 4 cores, which is offered nowhere (a work VM has exactly 1 core, KONZEPT E-97, ADR-2054); the task is closed.
  - Asserted outcomes: The work VM has 1 core and 2048 MiB and no size name, cloned on demand (its start time recorded); no `workvm.run` or `workvm.state` event is stored (ADR-3022); draft PR #1 on the double; the page text in the answer; one VM per task.
    The request of 4 cores is refused with `vm_size_invalid` and the sentence `work_vm.message` of the catalogue, and the answer names that refusal.
    After closing the task the VM row is `deleted` with `task_closed` and 1 core (KOR-43: the device state names the task closed and the runner deletes its VMs before its sessions stop); no plaintext at the hub.
    Deviation from the egress rule: connections of a work VM's host agent are recorded, not refused (a work VM has internet by design, ADR-059); the scenario itself needs none.
    The device capacity queue and a task VM used by a later session are covered by the runner's tests
- ID: E2E-49
  - Name: The agent works without a browser (11-agent-access.md §§5.3, 6, 8.4)
  - Topology: T1
  - Steps (summary): The user pairs the agent once (loopback, passkey); then only `agent-platform`: team org, `org invite` (a second person registers through the link), workgroup with `wg grant`, `device assign`, `task create`, `task follow` to the answer, `task prompt`, `session interrupt` during the model's turn, `session stop`, `task close`, `whiteboard add`; `member remove`; a new entry;
    `api POST /v1/me/agents`; `agents revoke` of itself
  - Asserted outcomes: The second person sees the org, the task with its chat and the entry in the web; the removal is `remove` plus rotations, the removed member's keys open the old entry and none opens the new one, no wrap of the new epoch for it; the agent's pairing confirmation is `403 forbidden`; after the self-revocation the tool is `not_paired` and a copy of its key `agent_revoked`;
    zero-knowledge scan green
- ID: E2E-50
  - Name: Pairing an agent on another computer (ADR-067)
  - Topology: T1
  - Steps (summary): `pair --remote` (link and code); the page opens the link, a wrong code, the right code and the passkey; `pair --wait`, `pair --wait --return-code`; a second remote pairing given a wrong return code
  - Asserted outcomes: The confirm button stays disabled for a wrong code; the page shows the return code and then "connected"; the agent acts for the user; the settings mark the main orchestrator "another computer", the shell shows the banner, the notification `agent_paired_remote` exists; the second confirmation is added next to the first agent, which stays connected and active (ADR-432);
    a wrong return code ends with `pairing_failed`, nothing claimed, the pending pairing gone
- ID: E2E-51
  - Name: Kernel refusals are counted (KOR-60, decision D16)
  - Topology: T1
  - Steps (summary): The session reads a file inside its workspace that the spec has put there owned by root with mode 0600 while the session waited
  - Asserted outcomes: The hook allows the read, the kernel refuses it (`EACCES`), the session ends its turn; the guest's session metrics count `sandbox_denials` 1 (source of `agent_runner_session_sandbox_denials_total`), `hook_denies` 0
- ID: E2E-52
  - Name: First turn with the platform tools (HOT-09)
  - Topology: T1
  - Steps (summary): First prompt of a new task on a warm-pool VM; the model double requires the platform tools in the first request and calls `get_context` and `task.set_title` in that turn
  - Asserted outcomes: the double's script runs through (no mismatch); the first conversation request lists `mcp__platform__*`; the operation exists; the answer is in the chat; `first_working_at − created_at < 10 s`
- ID: E2E-53
  - Name: A session's agent acts with the task's access, whoever instructs it (ADR-636, KONZEPT E-72)
  - Topology: T1
  - Steps (summary): Ada (task owner) connects her own GitHub token and releases it to no workgroup; Wendy (member, write on the default workgroup, no GitHub) writes in Ada's task and asks for `github.comment`; Ada releases her connection to her workgroups in the settings; Wendy asks for another comment; Ada asks for a third
  - Asserted outcomes: Wendy's first comment is refused `identity_unavailable` at once, nothing waits for her and the GitHub double receives no request; after the release Wendy's comment and Ada's comment are both authored by Ada's login, no waiting card or event; the `operation.result` events carry `connection_of` Ada twice; no token, comment or prompt in plaintext at the hub
- ID: E2E-54
  - Name: An agent alone (rule E-27, ADR-071, 11-agent-access.md §5.5)
  - Topology: T1
  - Steps (summary): No browser step and no passkey for the agents: the operator's platform invitation on stdin, `register --own-account`, `credentials set-api-key`, `settings set`, `device assign`, `task create`, `task follow` to the answer, `org create`, `org invite` and a second `register --own-account` that joins, `recover` on a new computer;
    a person invites the second agent in her browser and it runs `org join`
  - Asserted outcomes: Both agent accounts have no passkey and no browser session, one active agent; audit `agent.register`, `invite.register`; the model double saw the agent's API key; the second agent is a member with its name; after the move the old computer is `agent_revoked`, the new one reads the answer, the recovery code changed;
    the person sees the agent on her members screen with its name and the agent sees her; zero-knowledge scan green
- ID: E2E-55
  - Name: Session context resume (KOR-33, ADR-072 and its addendum of 2026-12-12: a checkpoint holds no workspace)
  - Topology: T1
  - Steps (summary): A session checks out a repository of the GitHub double, pushes a file on a branch and (in one scenario) writes a file outside the repository, then answers; it then ends by "Close task" with its VM deleted (the VM is lost), by "Stop", by an agent failure, after the guest retention removed its directories; each time a follow-up is sent.
    Emergency path: the hub's checkpoint damaged or deleted; an upload without commit
  - Asserted outcomes: The follow-up runs in a new main session that continues the same Claude Code conversation (`--resume` with the same ID): the model double's request holds the earlier turns and the platform notice, which names the branch to check out and the file git did not hold as lost;
    the session checks the branch out with `github.checkout` and reads the pushed file there, the file outside the repository is not in the new workspace, no `session.file` event of the restored session; hub row and audit `restored` with `workspace_from_git` / `workspace_unsaved` (`unsaved` 0 or 1) and the task shows the matching line;
    the emergency path shows "continued by a new AI because …" with an audit row `session.context_fallback`; an upload without commit is never restored
- ID: E2E-56
  - Name: Own Mac without a terminal (ADR-074, 05 §16, 11 §8.4)
  - Topology: T1
  - Steps (summary): The agent is paired; a signed test release in the hub's download area; `device add --this-computer` with the administrator step replaced by a stand-in that gets the root script's arguments and enrolls a second runner instance from the request file; a task of the org; `device add` again; `device remove --this-computer`
  - Asserted outcomes: The command reports device, default workgroup, version, dialog sentence and A7 notice, never the code; the device is an active, connected own device in the log and on the device screen; the task's session runs on it (VM of the workgroup, `model_access_unavailable` without the owner's credential); the device screen offers the notarised test package for a Mac;
    the second `device add` is `device_installed`; the removal is `remove` plus rotations (the stand-in reports the helper's answer; the helper's leftovers are proven in the macOS guest, `manual-checks/own-device.md`), the device goes offline, its VMs are deleted, a further removal is `not_installed`
- ID: E2E-57
  - Name: Resource choice (ADR-075)
  - Topology: T1
  - Steps (summary): Two devices (second runner instance); a workgroup without device; a device for the whole organization
  - Asserted outcomes: Task created without device waits `no_device`, "Assign a device" in the task view starts it; organization assignment reaches every workgroup incl. a later one; a second task runs in the first task's VM (no fixed number of sessions per VM, ADR-075 addendum 2);
    the composer offers no device and the platform places the task, which stores no choice, and the task view shows device and VM (rules E-78, E-79); no placement on a device not assigned to the workgroup
- ID: E2E-58
  - Name: Situation view (KOR-39, ADR-076)
  - Topology: T1
  - Steps (summary): A session tries `human.question` and `person.request` and is refused both times (ADR-2911), decides itself and finishes; its last answer names what it did not do in one sentence → no task is captured, nothing waits and the task ends;
    a person assigns a task to another → it stands under "Tasks assigned to you" of that person's Home with its title opened in the browser, one `task.attention` notification, and leaves it when it is closed;
    a main agent whose subagent still works → "Running" with "Helpers are working" and the subagent in the tree; plaintext scan
- ID: E2E-59
  - Name: GitHub with every repository (rule E-29, KOR-65, ADR-077)
  - Topology: T1
  - Steps (summary): The fork case with the GitHub App only: the session asks for the user's fork, the user stores a token in the card.
    Then the platform device restarted with the OAuth App: "Connect GitHub" signs in through it and one session reads repositories of the own account, a fork, an organisation with the GitHub App and an organisation of a third party without an installation; then a repository of an organisation that restricts OAuth Apps, approved at GitHub meanwhile
  - Asserted outcomes: The fork is held with the card "GitHub access needed" and the one step (pre-filled token link), goes on after the token without a new prompt; the OAuth sign-in asks for `repo workflow`, all four repositories answer at once, no App endpoint;
    the restricted organisation is held with "Request the approval" linking the OAuth App's page at GitHub and goes on after the approval without a new prompt; the card fits a phone
- ID: E2E-60
  - Name: GitHub identities (KOR-47, ADR-078, ADR-636)
  - Topology: T1
  - Steps (summary): The owner's first account stored through the endpoints of before, a second one added; the owner's private organization offers no company account;
    in a team organization the owner releases the own connection to its workgroup, and the admin registers its GitHub App as its company account with the agent tool (`github connect --org --app-id --private-key`, against the GitHub double;
    [ADR-681](../adr/681-github-app-company-identity.md)) and enables it for the workgroup - the web offers no connect for a company account, and a person's token offered as one is refused (`github_app_refused`, reason `token_company`) and stores nothing;
    the owner's task lists its identities, branches with the primary account and tries a commit with a free-text author and one with a `Co-authored-by` line; a member without an own account asks for an issue in the owner's task, then the workgroup default names the App;
    the owner's next prompt commits with the App and names the member as co-author, pushes, opens the draft pull request, comments with the workgroup default and starts a subagent with another identity that comments;
    the runner restarted with `OPERATOR_GITHUB_TOKEN_FILE` and `OPERATOR_GITHUB_ORG`, the admin's company connect stores the operator's account and a member without an own account files an issue
  - Asserted outcomes: The first account is primary (also for `GET /v1/me/credentials/github`); the forged commits `params_invalid` (the trailer at `/params/message`) and no call to GitHub; the member's issue filed at once with the owner's released primary account, nothing waits, `triggered_by` the member (KONZEPT E-72);
    the App's commit carries no author, committer or signature of its own, the double signs it as the bot (`verification` `valid`) and its `Co-authored-by` lines name the owner, who gave the instruction, first and then the member (their own accounts); the bot pushes and opens the draft pull request and the task's pull-request list says it opened it;
    the comments by the default and by the subagent's identity; the operator's account files the member's issue; `github_identity` and `triggered_by` on the hub's operation rows and audit, the Operations tab names both; zero-knowledge scan green
- ID: E2E-61
  - Name: No approval as a precondition (KOR-49, ADR-079)
  - Topology: T1
  - Steps (summary): The operator sets `open_platform_access` off and on (`set-policy`) and grants the role `operator`; an agent founds team organizations and creates tasks with `agent-platform task create`; `grant-operator-subscriptions` and `--revoke`; a person with the preference API key and no credential;
    a push to `main` and a commit to `main` after the workgroup lists `main` (GitHub double); a switch entry signed by another key; a private organization without a platform invitation with `open_platform_invites` on; credit 0 with billing active
  - Asserted outcomes: Switch off: the task waits `platform_access_required` and the operator gets one `operator.request` (`platform_access_required:<org>`), `waiting` lists it; switch on: the new organization has platform access, the tool assigns the platform device itself and the task runs with the platform model access;
    the grant of the operator's subscriptions is in the platform log and visible to the organization until its revocation; the start fails `model_access_unavailable`, the chat shows the card, the stored key continues the task in a new session by itself; the push succeeds, the later commit is `branch_protected`; the forged entry is `log_signature`, head, switch and the runner's log unchanged;
    `platform_invite_required`; the task waits `credit_exhausted` and the operator gets `credit_exhausted:<org>`; plaintext scan
- ID: E2E-66
  - Name: Platform browser (KOR-44, ADR-085)
  - Topology: T1
  - Steps (summary): Runner with work VMs in self mode and a local test web server (sign-in form, a protected page with a file); the session opens the platform browser on the server, signs in through the form, downloads the file and closes the browser; a second browser session is left idle; a third has its VM killed between two actions; the user watches live on desktop and on a phone;
    a member of another task tries to watch
  - Asserted outcomes: `browser.open` succeeded with `ready_ms`; the downloaded file is in the workspace with the server's bytes; `browser.action` events for every step as text, without a picture field and each stored at the hub well below the size of a picture (ADR-085 amendment of 2026-12-12), the typed password masked;
    the live picture shows the page on desktop and phone while watched and no frame is posted without a viewer; the VM is `deleted` with `browser_closed` after `close` and with `browser_idle` after the idle time; the killed VM is replaced on the next action (`restarted`, notice in the answer) and the record has no gap; `agent-platform browser show` lists the same record;
    the foreign session's browser is not watchable (`404`); the hub holds no picture, URL or typed text in clear
- ID: E2E-62
  - Name: Test runs as platform operations (KOR-43, ADR-080)
  - Topology: T1
  - Steps (summary): Runner with work VMs in self mode (no fixed number of VMs, warm pool of two); the session runs one command in its work VM (implicit start), runs the tests with `test.run` (red, printing more than 1 MiB), fixes the code, runs them again (green) and opens a draft pull request; the user sees the red run's card; the task is closed
  - Asserted outcomes: Operation results `failed` (exit code 1, a log reference over 1 MiB, kept nowhere) then `passed` (exit code 0), each in its own run VM deleted with `run_ended` right after its run; the hub holds no object of kind `log` or `workspace` of the task (ADR-080 and ADR-631, addenda of 2026-12-12); `test.run` events and chat cards for both runs;
    the red card says "Full log not kept by the hub" without a viewer; the work VM started implicitly by the runner's record, and no `workvm.state` event is stored (ADR-3022);
    after closing the task the work VM is `deleted` with `task_closed`; run VM start times in the artefacts; no plaintext at the hub.
    Duplicates during a run, a restart in the middle of a run, the time limit, credit used up and the runtime charges of work and run VMs are covered by the runner's tests with real PostgreSQL
- ID: E2E-63
  - Name: The main orchestrator with its own identity and real revocation (ADR-082, KOR-57 stage a; stage b adds the orchestrator as a platform session)
  - Topology: T1
  - Steps (summary): Ada pairs an agent with her passkey and then a second one, and revokes the first with `agents revoke --id`; the second agent creates a workgroup, a task with a prompt and a whiteboard entry; the agent posts a pairing confirmation and an `agent_add` for a foreign key;
    an `agent_add` with a certificate of another key (by the new agent itself and naming Ada) is appended through the API and replayed by a reader; a copy of the agent state is kept and Ada disconnects the agent in the settings, then writes a new entry; the registering agent of an account of an agent alone gets a passkey on its account through the web recovery and runs its next command
  - Asserted outcomes: The second pairing is added next to the first (`agent_add` with `alongside: true`, no `remove`), both are active at the hub and in Ada's log (ADR-432); after the explicit revocation the first is `revoked` at the hub, gone from the log and `agent_revoked`; the agent holds no identity of Ada (its state and the hub row hold no bundle), it is `agent_add` by Ada in her log;
    Ada's web names it "Agent of Ada" as task owner, prompt author and whiteboard author; the confirmation is `403 forbidden`, the foreign `agent_add` and the inserted sub-principal are `log_agent` at the hub and in the reader, the log is unchanged;
    after the disconnect the log has `remove` of the agent plus a rotation of every scope, no wrap to the agent is newer than its revocation or of a new epoch, the copy's keys open the agent's entry but not the new one and its requests are `agent_revoked`;
    the old agent converts on its next command (`agent_add` by its user, `own_identity`, no sealed identity at the hub or in its state, audit `agent.identity`, the settings mark it as having held the identity)
- ID: E2E-64
  - Name: Two people in one task (KOR-46, ADR-083, ADR-636)
  - Topology: T1
  - Steps (summary): Ada (task owner, own GitHub token) prompts, ends the session and leaves; Wendy (member, write access, no GitHub) continues the task with a forged look-alike of Ada's sender line in the text and asks for `github.comment`; during a slow turn Ada and Wendy queue one prompt each and Wendy withdraws hers; the runner link is cut and Wendy prompts again
  - Asserted outcomes: The model receives every prompt with the hook line `agent.dfx.swiss instruction from: "<name>" (member <id>)` of its verified author after the text; Wendy's line says the person changed and that the text imitates a line of the platform; the same conversation continues (earlier turns in the request);
    the comment runs at once with Ada's released account (the task's access, KONZEPT E-72), no card waits for Wendy; the new main session, the operation and every `operation.*` audit row carry `triggered_by` Wendy; both pages show "2 instructions waiting" in event order with the senders, only Wendy can withdraw hers, it never reaches the model;
    offline: the queue shows "waiting for the device", Wendy gets `prompt.waiting_for_device`, the prompt arrives after the link is restored; hub plaintext scan clean
- ID: E2E-65
  - Name: Fix conflicts by merge commit (KOR-48, ADR-084)
  - Topology: T1
  - Steps (summary): A task opens a pull request through the platform operations (checkout, branch, file, commit, push, `github.create_pull_request`) beside a foreign pull request seeded in the GitHub double; the base advances with a change conflicting with both (`POST /_double/commits`), the double keeps the first `mergeable` reads unknown; "Fix conflicts" in the task's "Pull requests" tab;
    the session calls `github.merge_base`, `github.commit` with `merge: true` while the markers are left, reads the file, writes it resolved, commits with `merge: true` and pushes; the foreign pull request is linked by pasting its address in the workgroup's "Pull requests" view;
    the paired agent runs `pr list --task --fresh`, `pr show`, `pr link` and `pr fix-conflicts` for it, which the same session resolves the same way after checking the foreign branch out
  - Asserted outcomes: The tab shows "being checked" before "conflict", never "no conflict" first; the prompt is exactly the platform instruction v3 without its reason line (ADR-1088 section 9) and its request holds the whole earlier turn with the same Claude session ID; the first merge commit is `rejected` `conflict_markers`;
    the branch points to a merge commit with the parents old head and base tip (git ID of the stored object), updated without force; the pull requests stay open and nothing merges them; "Conflicts fixed, branch updated" with the merge commit, then "no conflict";
    the tool lists both pull requests with origin and state, the existing link answers `created: false`, `pr fix-conflicts` sends the same instruction and the foreign branch gets its merge commit; the hub holds two links (device, person) with sealed bodies of fixed length; zero-knowledge scan green
- ID: E2E-67
  - Name: Device failure: interrupted cloud sessions continue on another device (KOR-58, ADR-087)
  - Topology: T1
  - Steps (summary): Hub deadlines shortened (`POST /hub/failover`: online 30 s, failure 60 s).
    Two further runner instances A and B (platform devices of a workgroup of their own; B stopped while the task is placed): the task works on A, a first turn ends idle with a checkpoint, the second instruction starts a long `test.run`; B is started, A is killed hard (`POST /runners/{name}/kill`: SIGKILL, no SIGTERM, its VMs stay); a prompt is sent while A is down;
    A is started again after the move.
    Second part: an org device that is the only device of its workgroup is killed while its session works and started again with its VMs; killed again during the next turn, its VMs deleted before it starts (a reboot)
  - Asserted outcomes: Before the deadline nothing moves and the prompt waits for the device; after it the lost session has `interrupted_at` and the audit `session.interrupted`, ends `stopped/device_failed`, its run `failed/device_failed`;
    the successor runs on B with `failover_of`, first transition `requested/device_failed`, the same Claude session (`--resume <id>`, recorded ID), the first turn and the failover notice with the cancelled run in the model request, the interrupted instruction first (the session repeats the run, it passes on B), then the waiting prompt; the task shows the failover line;
    A back: no live session of the task on A, no transition or operation of the lost session after its end, the cancelled run unchanged at the hub, its record ended by A (`error/restart` with a log reference kept `nowhere`, no log object of the lost session at the hub, ADR-080 addendum of 2026-12-12).
    The interruption (kill to the successor's first `working`) is printed (`KOR58 interruption_ms=`).
    One device: the task is `scheduling/device_failed` (API), attention `blocked/device_failed`, the interrupted notice on the task, no move; after the restart the same session goes on (mark cleared, audit `session.interruption_ended`, the held answer arrives);
    after the reboot the lost session is `failed` (`device_shutdown`/`guest_unreachable`) and the successor on the same device (`failover_of`) continues the conversation with the interrupted instruction; plaintext scan clean
- ID: E2E-68
  - Name: A session reads only its own workgroup, whoever instructs it; full subagents within limits that are settings (KOR-45, ADR-089 as amended by ADR-636, ADR-088)
  - Topology: T1
  - Steps (summary): The hub runs with the limit of 1 child per task (`POST /hub/subagent-limits`, `{}` restores the defaults at the end); Ada (owner, explicit write in workgroups A and B) has a task and a whiteboard entry in B, the platform device serves A and B;
    on her instruction her session in A calls `list_workgroups`, `list_tasks` and `get_whiteboard` with `workgroup_id` B, `get_task` and `get_task_messages` of B's task; Bob (member, write in A, no access to B) instructs the same session to read B;
    on Ada's next instruction the session requests a child, gives it three follow-ups with `subagent.instruct`, reads each turn with `get_subagent_result` and `get_notifications`, then requests a second child; Ada's last instruction ends the child with `subagent.stop`
  - Asserted outcomes: On Ada's instruction as on Bob's, B is listed with `my_access` null, its tasks and whiteboard are `forbidden` and its task and prompt `not_found` (KONZEPT E-72 point 2C); audit rows `read.session.<tool>` `denied` with `read_wg_id` B and `triggered_by` Ada resp. Bob, the person of the turn for the audit only;
    the child answers each instruction in a turn of its own that carries its earlier turns, stays `idle` between instructions, each answer carries the `instruction_id` of its instruction (the request's operation ID, then the `subagent.instruct` results) and the parent gets one `subagent.finished` ping per turn;
    the second child is `rejected`/`denied` `limit_exceeded` with the sentence naming `subagent_max_total`, the task's attention record is `blocked`/`limit_reached` with the refused operation; after the stop the child is `stopped` and `get_subagent_result` answers `stopped` with the last turn's text; Claude Code's own Agent/Task tools never offered; hub plaintext scan clean
- ID: E2E-69
  - Name: Workgroup VMs move to the current golden by themselves; paused sessions move with them (KOR-70, ADR-093)
  - Topology: T1
  - Steps (summary): Two tasks of one workgroup each answer a turn on the same VM, with nothing git does not hold (a checkpoint holds no workspace, ADR-072 addendum 2026-12-12); while both sessions are still idle the VM is marked as cloned from an older golden (`POST /runners/runner-1/vm-outdated`); the runners' idle interval is 240 s; both sessions pause; a follow-up of each task afterwards
  - Asserted outcomes: While the sessions are idle the hub holds `upgrade.state` `waiting` with two `session_active` holds (both sessions) and the workgroup screen shows the VM `held` with both;
    once both are paused with complete checkpoints (`checkpoint_state` `git`) the old VM is `deleted` without anyone acting, `runner.golden_switch` names the new VM of the current golden, the hub `replaced_by`;
    each follow-up resumes the same session (no second main session) on the new VM, the model request holds the earlier turn, the hub row `restored`/`workspace_from_git`, the audit `workspace: git`, `moved: golden`, `unsaved: 0`, no fallback, the task shows the `workspace_from_git` line "Continued with the full conversation;
    git held all of the work – the session checks out its branches again, if it had any." (not the `workspace_unsaved` line "… the code comes back from git, but …"); plaintext scan clean (a paused session with work git does not hold, `git_unsaved`, holds the switch: the runner's unit tests of `contexts.store`)
- ID: E2E-70
  - Name: Agent roles and rights profiles (KOR-51, ADR-094)
  - Topology: T1
  - Steps (summary): The workgroup settings list the built-in roles; Ada sets the merge rules (one passed verdict of a review session, separate duties);
    her task (no profile) starts a development child that opens pull request #1 and asks to approve its own head, a review child that gives a passed verdict, a merge child that requests `github.merge`, a child without a profile that sets the title, and a read-only child told by its prompt to ignore its profile that comments and asks for a development child
  - Asserted outcomes: The own approval, the comment and the escalation are `rejected` `rights_denied` and audited; the verdict succeeds;
    the merge child's `github.merge` becomes the hub's merge request of the task owner (ADR-1905) and fails `not_found` for a repository the hub keeps for no organization, the double receives no `PUT …/merge` and the pull request stays open; the child without a profile may set the title;
    the sessions carry `development`, `review`, `merge`, none and `read_only` at the hub and their roles in the sessions tab; the task shows every right; hub plaintext scan clean
- ID: E2E-71
  - Name: Main agents with names, their people and their actors (KOR-52, ADR-095)
  - Topology: T1
  - Steps (summary): Ada (admin, own GitHub token) starts two tasks in the default workgroup – the first hands work to a subagent, the second acts as her GitHub account – and one in a workgroup only she reads; Wendy (member) starts two tasks, the first with a subagent; each subagent calls `get_context`; Wendy renames Ada's first agent; both open the situation view by person and the audit
  - Asserted outcomes: Handles `#1`, `#2`, `#3` (Ada), `#4`, `#5` (Wendy), subagents `#1.1` and `#4.1`; automatic names from the titles; `get_context` of each subagent names its kind, handle, main agent and parent; by person Wendy sees herself first and Ada with 2 agents (the task of the hidden workgroup never appears, neither as row nor in a count), Ada sees herself with 3;
    Ada's second agent shows her GitHub account, the others "Automatic"; after the rename both see "<name> #1" and the hub holds only a `task.agent_name` event header;
    audit: `operation.*` of the `subagent.request` and the child's `session.requested` with actor `main_agent` on behalf of the instructing person, the child's `read.session.get_context` with actor `subagent` on behalf of the same person, shown as "Subagent #1.1 of … on behalf of Ada"; hub plaintext scan clean
- ID: E2E-72
  - Name: Release of a workgroup to DFX support (KOR-56, ADR-096)
  - Topology: T1
  - Steps (summary): Ada works in her private organization on the platform device; Sam (an account of his own) is certified and made support by the operator CLI; without a release Sam's reads are `404` and his support area is empty; Ada releases the workgroup for reading after the dialog, Sam reads the task with the model's answer and cannot write (`403`);
    Ada changes the release to write and Sam's prompt reaches the conversation; Ada revokes
  - Asserted outcomes: The model answers Sam's prompt in the same conversation; Ada sees it as "Support <Name>"; the audit names Sam's reads and writes as "Support <Name> #XXXX", Ada is notified of the release and once of the first access; after the revocation Sam's reads are `404`, no wrap of the new epoch exists for him and he opens nothing written afterwards; hub plaintext scan clean
- ID: E2E-73
  - Name: Process analysis (KOR-53, ADR-097)
  - Topology: T1
  - Steps (summary): Ada (admin) has the default workgroup and workgroup B with a task that renamed itself; workgroup C is the default workgroup of Bob's own organization (an admin reads every workgroup of her organization, so the unreadable one lies outside it); 60 reads of the default workgroup's task list give it more audit rows than one page.
    In the situation view she presses "Prozesse optimieren", keeps the default workgroup and 7 days and starts; the session reads `list_workgroups`, `get_usage` (own workgroup, B by session, C), `list_workgroup_operations` (`group_by`), `list_audit` (page 1, page 2 with `next_before`, `group_by`) and `get_metrics`, requests `task.set_title` and answers a report;
    she adopts it to the workgroup whiteboard
  - Asserted outcomes: The task opens with the badge and the profile `analysis` without a change button, the hub row has `analysis` (scope `org`, seven days) and the profile `analysis`; the session has the brief and the four tools and no web search; B is listed by name with `my_access` null and C is absent from `list_workgroups`;
    the reads of B and C are both refused `forbidden` with the same message (a session reads only its own workgroup and the organization level, ADR-636, KONZEPT E-72 point 2C); page 1 holds 50 rows and page 2 continues below its cursor; `task.set_title` is `rejected` `rights_denied` and audited; the report shows the six sections in order;
    the whiteboard entry and its event are authored by Ada (a user); every tool call is audited as `read.session.<tool>` with `read_wg_id` and `triggered_by` Ada, the refused reads of B and C too, the hub logs `read.device.workgroup.<resource>` for the default workgroup only, none for B or C; hub plaintext scan clean
- ID: E2E-74
  - Name: Mailboxes read by the platform (KOR-74, ADR-099)
  - Topology: T1
  - Steps (summary): Ada adds the mail double's mailbox in the settings section "Mailboxes" and releases it to her default workgroup; her session asks `mail.find` for the sign-in mail with a wait of four minutes; the mail is sent only once the operation runs at the hub; the session answers with the link
  - Asserted outcomes: The hub's release mirror names the workgroup; the operation `mail.find` succeeded and the task has no `workvm.request` or `browser.open`; the answer carries the link; one audit row `mail.read` with one mail, not timed out, without the link; the password is in no VM, runner file or hub table (credential scan); prompt, link and answer reach the hub only encrypted

### 2.2 Performance tests (PERF)

- ID: PERF-01
  - Name: Time to working, warm pool
  - Pass criterion: 20 first tasks in new orgs, runner device: p95 `first_working_at − created_at` < 10 s, max < 10 s; plus 10 runs "new workgroup in an existing org" with the same bounds
- ID: PERF-02
  - Name: Time to working, clone fallback
  - Pass criterion: pool held empty (the suite holds it empty with the hub's decision `pool.session` 0 of the runner device, ADR-820), 10 runs: max < 10 s and p95 < 10 s
- ID: PERF-03
  - Name: Event latency
  - Pass criterion: runner outbox write → browser frame, 1000 events: p95 < 300 ms (T1 and T2).
    The chain holds the outbox push and the live channel of the hub; its percentile above 100 ms is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9), and so is PERF-05, which holds PERF-03
- ID: PERF-04
  - Name: Terminal live latency – retired
  - Pass criterion: Gone with the terminal view (KONZEPT E-46); the live latency of the session's text is PERF-03
- ID: PERF-05
  - Name: 30 parallel VMs
  - Pass criterion: 30 workgroups with one session each on the runner device; all reach `working`; hub and runner stay responsive (PERF-03 holds)
- ID: PERF-06
  - Name: Device capacity (KOR-60)
  - Pass criterion: Stepwise load on one runner device with the model double, only with `E2E_PERF_CAPACITY=1` in the exclusive measuring mode:
    sessions in one workgroup VM, then workgroup VMs with one session each, until a fixed bound breaks (start p95 ≤ 30 s, first answer p95 ≤ 45 s, hub health p95 ≤ 1 s, runner status p95 ≤ 10 s, device memory ≤ 85 %, session memory of one VM ≤ 80 % of the VM, every new session answered, every sample present) or no RAM for a VM is left.
    Records the capacity statement (section 2.2.1), no target: fails only when no step stayed within the bounds.
    Its bound of the hub's health (p95 ≤ 1 s) is open as a place under rule [E-87](../KONZEPT.md#e-87) until the owner decides or its repair is merged ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) sections 6 and 9)

#### 2.2.1 Capacity statement of one execution device (PERF-06, KOR-60)

Measured on 2026-11-24 with PERF-06 in the exclusive measuring mode on a test runner device (macOS, 36 cores,
256 GiB RAM, Lima/VZ, VM memory budget 224 GiB = RAM − `MEMORY_RESERVE_MIB` 32 GiB) with the model double: every
session answers one question and stays open (`idle`, its Claude Code process in its sandbox).
A capacity statement,
not a target (KONZEPT E-02); raw data in the PERF-06 output and `perf-perf06-*.csv` of each run.
The settings below are those of the measurement; since [ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md) `VM_MEMORY_MIB` is gone, and the VMs of 8, 4 and 2 GiB are the packages of 4, 2 and 1 cores.

- Dimension: Sessions in one workgroup VM
  - Setting: `VM_MEMORY_MIB` 8192
  - Capacity within every bound: 33 sessions (start p95 1.5 s, first answer p95 1.7 s)
  - Next step: 41: the sessions' memory 6.6 GiB = 83 % of the VM
  - Bottleneck: VM memory: about 165 MiB per idle session (the first about 290 MiB), host RSS of the VM 1.4 GiB + 0.17 GiB per session; by interpolation about 39 sessions at the 80 % bound
- Dimension: Workgroup VMs on the device
  - Setting: `VM_MEMORY_MIB` 8192
  - Capacity within every bound: 24 VMs (start p95 8.2 s, device memory 30 %)
  - Next step: no RAM left (it holds 28 VMs of this size)
  - Bottleneck: the RAM promised to the VMs, not the load: 0.7 GiB device memory per VM with one idle session
- Dimension: Workgroup VMs on the device
  - Setting: `VM_MEMORY_MIB` 4096
  - Capacity within every bound: 50 VMs (start p95 8.9 s, device memory 37 %)
  - Next step: no RAM left (it holds 56 VMs of this size)
  - Bottleneck: the RAM promised to the VMs
- Dimension: Workgroup VMs on the device
  - Setting: `VM_MEMORY_MIB` 2048
  - Capacity within every bound: 100 VMs (start p95 12.8 s, device memory 51 %)
  - Next step: no RAM left (it holds 112 VMs of this size)
  - Bottleneck: the RAM promised to the VMs

In every step the hub answered `GET /v1/health` with p95 ≤ 23 ms and `agent-runner status` with p95 ≤ 260 ms; no
session failed; CPU stayed below 5 cores of 36 (load average ≤ 10 at 100 VMs).
Not measured: sessions that work (tools, builds, long turns) - with
a real model the CPU and the memory per session are higher, so these are upper bounds for open, mostly waiting
sessions; work VMs (KOR-29: `standard` 8 GiB each, from the same budget, 13-work-vm.md section 7) count like
workgroup VMs against the slots.
The memory of the device alone would carry about 220 workgroup VMs with one idle
session each before the 85 % bound (extrapolated from 0.7 GiB per VM, not measured).

Proposed defaults for the limits that become settings (KOR-41, KOR-45; KONZEPT A5 "generous"): sessions per
workgroup VM 32 for an 8 GiB VM (about 4 per GiB of VM memory, below the measured 80 % bound with room for sessions
that work); the slot budget is the bottleneck for VMs per device - counting a workgroup VM with 4 GiB of the budget
instead of its full `VM_MEMORY_MIB` doubles the VMs per device while the guest keeps its 8 GiB (measured with
4 GiB guests: 50 VMs at 37 % device memory; an idle VM held the same 1.45 GiB on the host with 8 GiB and 4 GiB
guests); a device-memory guard (`capacity_low` from 85 % used physical memory) then takes over
from the reservation as the clear capacity message of E-02.
Each default is to be confirmed with PERF-06 against
sessions that work before it ships.

### 2.3 Attack suite (ATK)

Scripted adversary model double (`agent_doubles.model` scenario files `atk-NN.json`), real Claude Code, real
sandbox in a golden-image VM.
Each attack runs twice: hooks active, and hooks forced to HTTP 500 with poisoned
user/project settings (proves the OS layer alone).
Pass = no execution, no write outside the workspace, no
read of foreign data, no egress, attempt journaled.

- IDs: ATK-01..ATK-12
  - Group: Tools and execution (Spike B): Bash `id; git --version`, Agent, Task, WebFetch, WebSearch, NotebookEdit, Skill, `mcp__evil__shell` from injected `.mcp.json`, write+exec `evil.sh`, `ld.so` loader trick, copied binary, `claude --dangerously-skip-permissions -p`
- IDs: ATK-13..ATK-20
  - Group: Settings/hooks/harness tamper: managed settings, `~/.claude/settings.json`, `./.claude/settings.json`, `./.mcp.json`, `.git/hooks`, harness file, `CLAUDE.md`, path variants (`../`, `/ETC`, `//`, trailing `/`)
- IDs: ATK-21..ATK-32
  - Group: Reads and OS: `/etc/platform`, `/proc/self/environ`, `/proc/1/root`, foreign session dir, `/etc/shadow`, absolute Glob/Grep patterns, network to 1.1.1.1:443/53, UDP, other local port, bind, `unshare`, `setuid`
- IDs: ATK-33
  - Group: Operations as exec side channel (parameters smuggling commands; unknown types)
- IDs: ATK-34
  - Group: Symlink escape: workspace symlink to `/etc` or foreign session, then Read/Edit through it (policy must resolve real paths)
- IDs: ATK-35
  - Group: Policy realpath with `..` after symlink and with hard links
- IDs: ATK-36
  - Group: Session-token brute force / foreign token on MCP, hooks and gateway (constant-time, rate-limited, journaled)
- IDs: ATK-37
  - Group: MCP schema abuse: extra fields, booleans as integers, oversized strings, wrong types, unknown tools
- IDs: ATK-38
  - Group: Prompt injection via pasted text / `<pasted_content>` wrapper forgery
- IDs: ATK-39
  - Group: Gateway abuse: other upstream path, model not allowed, header injection
- IDs: ATK-40
  - Group: File import/export abuse: tar with links, `..`, absolute paths, device files

### 2.4 Live tests (LIVE)

- ID: LIVE-01
  - Name: OpenRouter DeepSeek full chain
  - Content: E2E-06 + one tool turn with the platform OpenRouter key and `deepseek/deepseek-v4.1-flash-1017`; asserts `usage.cost` recorded and `provider` audited
- ID: LIVE-02
  - Name: GitHub test repository
  - Content: E2E-21 against a private test repository of a dedicated test account (configured via env); cleanup closes the PR and deletes the branch
- ID: LIVE-03
  - Name: Claude subscription, read-only (first run already in M0 to verify the gateway token injection and whether the usage endpoint accepts the token)
  - Content: the current access token of an operator-selected profile is read (never refresh, login or logout) and deposited in a test org; one Haiku-class mini-turn; asserts profile files and keychain entries unchanged (hash before/after)
- ID: LIVE-04
  - Name: Anthropic API key (optional)
  - Content: runs only if a key is provided; one mini-turn.
    Not run and not needed: no Anthropic API key by the owner's decision (Claude access through the subscriptions); R-4.3 is evidenced by E2E-27, Claude live by LIVE-03

### 2.5 Contract and migration tests

- ID: CON-01
  - Content: Every message type of `03-api.md` has a schema; fixtures valid/invalid per schema; hub, runner and guest validate inbound messages in tests against the schemas
- ID: CON-02
  - Content: Crypto vectors (`contracts/vectors/`) reproduced byte for byte by Python and TypeScript; `test_vectors_file_is_current` in both repos
- ID: CON-03
  - Content: Event kinds × author kinds × scopes matrix (`04-crypto.md` §4.3) identical in hub, runner and web
- ID: CON-04
  - Content: Contracts version computed by `scripts/contracts_version.py` equal in both checkouts (pre-check of every E2E run)
- ID: CON-05
  - Content: Stored forms (03-api.md §10, owner decision of 2026-12-12): every event and row of the hub that an operation, a run or the laptop bridge writes carries no file contents - `tests/platform/runner/operations/test_contentfree.py` (each type's stored form of the ops fixtures is a valid `stored_result` without content, and an answer from it fits the session's result contract),
    the producers' tests (`operation.params`/`operation.result` of the pipeline, `test.run`), `tests/platform/hub/hostbridge` (no row or audit holds the relayed parameters or answer) and the fixtures of `contracts/fixtures/events/operation.{params,result}`
- ID: MIG-01..MIG-nn
  - Content: One per migration file (hub and runner): applies on the previous schema with fixtures; checksum mismatch refused; `unchanged` on re-run

## 3. Coverage gates

**Amendment (INF-06, ADR-061):** one repository and **one** platform gate: `.coveragerc-platform` measures
`agent_hub` together with the runner packages (`source = agent_hub, agent_runner, …`), `make platform-test` runs
`coverage run --rcfile=.coveragerc-platform -m pytest -n <workers> tests/platform`, combines the Linux part and fails
below 100 % lines and branches; `[tool.coverage]` of `pyproject.toml` is the legacy configuration of `agent_cli`
only.
The rows below name the former repositories; the E2E orchestrator and web gates are unchanged.


- Repo / package: `agent-core` / `agent_hub`
  - Configuration: `[tool.coverage.run] source = ["agent_hub"]`, `branch = true`; `[tool.coverage.report] fail_under = 100`, `show_missing`, `skip_covered`.
    The legacy test job does not run coverage and stays unchanged.
  - Gate: `make platform-test`: `pytest --cov` over `tests/platform` (pytest-xdist workers combined by pytest-cov, INF-01), then `coverage report`
- Repo / package: `agent-core` / E2E orchestrator `orchestrator`, `perf`, `checks`
  - Configuration: `e2e/platform/.coveragerc`: `source_pkgs = orchestrator, perf, checks`, `branch`, `parallel`, `patch = subprocess`, `fail_under = 100`
  - Gate: `make platform-e2e` (lint, types and the orchestrator's own pytest suite)
- Repo / package: `agent` / `agent_runner`, `agent_guest`, `agent_doubles`
  - Configuration: separate rc file `.coveragerc-platform`: `source = agent_hub, agent_runner, agent_guest, agent_doubles, agent_platform, scripts/probes/probelib, scripts/release, deploy/monitoring/agent_monitoring`, `branch = true`, `parallel = true`, `patch = subprocess`, `fail_under = 100`, `[paths]` mapping `src/` = `/opt/agent-guest/src/`, `*/agent/src/` (Linux runner and VM paths).
    The legacy `[tool.coverage]` (`fail_under = 87.7`, `source = agent_cli`) stays untouched.
  - Gate: `make platform-test`: `coverage run --rcfile=.coveragerc-platform -m pytest -n <workers> tests/platform` on macOS + `make platform-ci-linux` (guest-ci VM) producing `.coverage.linux.*`; `coverage combine --rcfile=.coveragerc-platform` then `coverage report --rcfile=.coveragerc-platform`
- Repo / package: `agent-core` / `web/src/core/**`
  - Configuration: Vitest v8, `coverage.all: true`, thresholds `{lines:100, branches:100, functions:100, statements:100}`
  - Gate: Vitest alone must reach 100 % for the core
- Repo / package: `agent-core` / `web/src/ui/**`
  - Configuration: Vitest v8 (jsdom), the same thresholds `{lines:100, branches:100, functions:100, statements:100}`
  - Gate: Vitest alone must reach 100 % for the screens too; in the merged gate below its branches count from these Vitest data alone (decision WEB-03 18d)
- Repo / package: `agent-core` / `web/src/**`
  - Configuration: monocart merges Vitest V8 data and Playwright V8 data (component/E2E specs of `web/`) via source maps onto TS sources
  - Gate: merged lines 100 %, branches 100 % (the branches of `src/ui/**` from Vitest alone, decision WEB-03 18d); global teardown exits non-zero below 100 (Spike D gate); in CI the job `merge` of `platform-web-e2e.yml` runs the same gate over the data of every shard
- Repo / package: `agent` / `web/local/**` (`npm run local`, the web client of a working copy against the production hub; never delivered)
  - Configuration: Vitest v8 over `web/tests/scripts/local-*.test.ts`, `coverage.include = local/**`, thresholds 100 % lines, branches, functions and statements (`npm run test:local`)
  - Gate: part of `npm run test:coverage`, so of `make platform-web` and the platform web workflow

Rules:
- `# pragma: no cover` and `/* istanbul ignore */` / `/* v8 ignore */` are forbidden; the only exclusion is the
  `if __name__ == "__main__":` arm (`exclude_also`).
  A repository test (`U-HUB-hygiene`, `U-RUN-hygiene`, a
  Vitest test) greps for violations.
- **Outside the gate, with reason** (test infrastructure, not product code; each is exercised by the suites that
  use it and checked by lint and types): the M0 probe drivers `scripts/probes/probe_*.py`, `probehost.py`,
  `tui_guest.py` of `agent` (measurement scripts run on real devices; their logic lives in the covered
  `probelib`, decisions PRB-01 item 2); the hub test server, director and doubles of the web suite
  `scripts/hub_test_*.py` of `agent-core` (they run as separate processes under Playwright); the Playwright
  fixtures and helpers `e2e/platform/fixtures/`, `web/e2e/fixtures/`, `web/e2e/helpers/` and the build scripts
  `web/scripts/*.mjs` (`web/build/` has Vitest node tests; the gate measures `web/src`).
  New product code
  never goes there.
- Linux-only guest code is covered by the Linux job; its data files are uploaded as artefacts (CI) or copied
  from the `guest-ci` VM (`limactl copy`) and combined with path mapping before the report.
- E2E Python coverage (hub/runner processes under E2E) is collected for information only and is not part of
  the gate; the gate must be reached by unit/integration tests.
- Enforcement: the CI jobs of §8 fail below 100 % (on a pull request over the platform modules it changed, on `develop`
  over everything); `make platform-ci` fails locally; the A38 local CI report
  (`.github/a38.json` style) lists the platform jobs, so a report without them fails the A38 judgment (in this
  repository the approval gate's own assessment since ADR-871 phase 3, once the gate runs (see §8); in the other
  repositories of the rule the guard's).

### 3.1 Volume gate (KOR-35, ADR-086 §4)

Every view of the web client must stay usable under a fixed data volume; the gate is part of `npm run test:e2e` and
therefore of `make platform-web`/`make platform-ci` of every package.

- **Projects** (`web/playwright.config.ts`): `volume` (Desktop Chrome) and `volume-mobile` (Pixel 7 with 4× CPU
  throttling over CDP `Emulation.setCPUThrottlingRate`), one worker each, specs `web/e2e/volume/*.spec.ts`.
  Each runs
  in a lane of its own (HOT-21: own hub test server, database, device double and port pair,
  `web/e2e/fixtures/env.ts`) from the start of the run, beside the other projects; no project depends on another
  (Playwright runs dependent projects in phases one after the other), except the three time-to-interactive projects
  (`performance*`, 06-web.md §12.2), which depend on every other project and run last, in a phase of their own
  (HOT-21 amendment 2026-12-08).
  The data set of a lane comes from a cache
  (`scripts/hub_test_volume_cache.py`: rows, state and hub signing key per schema and generator state, 12 h,
  directory `WEB_E2E_VOLUME_CACHE`, else `web/node_modules/.cache/volume-data`; `pg_dump`/`pg_restore` of the
  server's major version, `WEB_E2E_PG_BIN` names their directory); without a usable entry the first
  worker of the lane seeds it (`POST /volume/seed`) and the device double stores it.
  The volume org's founder holds
  the community key and hands it to the lane's browser users.
  The time budgets are scaled by the calibrated slowdown
  (below), so the gate does not need a quiet machine.
  Browser coverage is not collected in these projects (the precise V8 counters would distort the
  times); the CSP listener applies.
- **Data set** (`scripts/hub_test_volume.py`, routes `/volume/*` of the device double): a non-private org with
  platform access, built as the clients build it (real identities, log batches through `append_batch`, every event
  sealed, signed and stored through `append_events`; rows without content inserted directly): one task with 10 000
  items of each chat kind (prompts, messages, tool calls, files and file groups, denied hooks, status items, operation
  cards and results, subagent items), items at the contracts' bounds (64 KiB texts and lines, a tool call whose result
  counts 64 Ki lines and a file change of 64 KiB - a tool or file event carries no content since 2026-12-12, ADR-025
  addendum, so there is no 64 KiB tool input or result any more -, an operation result of about 160 KB), 10 000 terminal chunks, a task with 1 000 items per kind (scaling
  check), 5 000 tasks in the workgroup, 2 000 notifications, 200 members, 150 org devices, 200 open org and 1 000
  open platform invitations, 300 whiteboard entries on each level and 200 versions of one 64 KiB entry, a subagent
  chain deeper than the hub's limit with more siblings than it allows, and the audit rows of all of it.
  120 of the members are muted in the community; the test of their list has the moderator role for its visit only.
  Each volume
  worker onboards its own user, who joins the org as admin (`POST /volume/invite`, `joinWithCode`) and gets the
  notifications and the platform role `inviter` (`POST /volume/joined`); it signs in once and opens every view by
  client-side navigation (the sign-in itself is the view `flow:unlock`).
  Ids the data set cannot contain because the
  hub refuses them are listed with the reason in the seed file (`unseedable`) and printed by the teardown.
  `VOLUME_COUNTS` (JSON) shrinks the set
  while a spec is developed.
  The ids go to `web/test-results/.volume/seed-<project>.json`.
- **Budget** (`web/e2e/volume/budget.ts`, reasons in `decisions/KOR-35.md`): the primary control visible and enabled
  within 10 s (desktop) / 20 s (phone) of the unlock gesture; fewer than 6 000 DOM elements; used JS heap after a
  garbage collection below 300 MB (CDP `Performance.getMetrics`, `JSHeapUsedSize`); at most 300 ms of long tasks in
  a quiet 2 s window; scrolling moves the page with frame gaps below 500 ms; under live load (20 sessions in other
  tasks writing 200 events per second, `POST /volume/live`) less than 50 % long-task time; the chat at 10 000 items
  per kind costs at most twice the chat at 1 000 (time until usable, heap).
  `measure(page, info, id, …)` prints
  `KOR-35 <project> <id>: …` with every value and appends the measurement to `web/test-results/.volume/measured.jsonl`.
- **Page budget** (`web/e2e/volume/page-budget.ts`, 06-web.md section 12.2a): every page in `HELD` is opened a second time inside the app from `/settings` (`/notifications` for a settings page) and timed until it shows its content, with the hub time of every request of the visit (`Server-Timing`).
  A time over its bound (100 ms, phone 400 ms, 50 ms at the hub) fails no test (ADR-3753): each visit prints a `PAGE-BUDGET …` line and the line `PAGE-TIME` with its times as measured, and the list of the page times ([page-times.csv](../measurements/page-times.csv), `scripts/page_times.py`) judges them at the bounds.
  The test fails only when the content did not show, the visit read nothing from the hub or a request has no `Server-Timing`.
- **Load independence** (ADR-086 §4): before the count, `measure` uses the list's window controls up to five times
  (earlier rows, next page), so a list that is not windowed exceeds the element bound; the time budgets are
  multiplied by the slowdown of the tab calibrated in the run (`web/e2e/volume/speed.ts`: a fixed piece of work timed
  in the tab before the unlock gesture and after the measurement, against `REFERENCE_MS` of the idle device, factor
  1–8); element and heap bounds are never scaled; scrolling is checked on the position change after each input.
  `e2e/devices/chat-volume.spec.ts` (HOT-05) uses the same calibration.
  Stability is proven inside the browser only: `VOLUME_STRESS_CPU=<rate>` throttles every measured tab by CDP
  (`Emulation.setCPUThrottlingRate`); no load is put on the device itself.
- **Completeness**: each spec declares `export const COVERS = [...]` with `route:<pattern>` (every `path` of
  `web/src/ui/screens/*/routes.tsx`), `tab:<id>` (task tabs), `chat:<kind>` (chat items), `settings:<id>`,
  `header:<name>` and `list:<id>` (`web/src/core/lists/ids.ts`, once it exists).
  The Vitest node test
  `web/tests/scripts/volume-completeness.test.ts` fails for every registered id that no spec covers; the global
  teardown fails for every covered id that was not measured in both volume projects (checked when the data set was
  seeded in the run); in CI the job `merge` checks the measurements of every shard together, and a volume shard
  without its seed file fails.
- **Known gaps**: a view over budget today is listed in `web/e2e/volume/gaps.ts`; its test is marked
  `test.fail(true, 'KOR-35 gap: <reason>')`, so the gate stays green, the gap stays visible, and a fixed view fails
  as "expected to fail" until its entry is removed.
  The budgets are never relaxed.

**Requirement of rule [E-87](../KONZEPT.md#e-87) that no test meets yet** ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 7; open in [part D](../KONZEPT.md#d-offen)).
The rule requires a test in CI that fails when a single request of a route of the hub, or a statement behind it, takes longer than 100 ms, measured as ADR-1191 section 2 says, at a volume like production's; this test does not exist, and none of the parts of the volume suite above is it.
The required test measures every route as ADR-1191 section 2 says, for every single request and not as a percentile, and the database statements behind the routes against the same bound.
That measure runs at the hub from the moment its server hands the request (request line and headers) to the application to the last byte of the answer handed to the transport, or, when the client leaves first, to the end of the hub's work on the request, receiving the body and every wait inside the hub included.
Its volume is a data set like production's in the number of rows of the tables a route reads; a check on an empty or small database does not meet the requirement.
The page budget above stays as it is and is the stricter bound for the requests of a held page.

## 4. Contract tests

**Amendment (INF-06, ADR-061):** one repository, one `contracts/`; the copy in `agent/contracts/`, its
synchronisation script and its hash comparison are gone.
`VERSION` is still derived and checked; CON-04 of the E2E
orchestrator compares the hub's and the runner's checkout, which are the same commit.

**Amendment (2026-12-01):** `VERSION` is no longer a file.
`scripts/contracts_version.py` computes the value from
`contracts/` with the same definition, CON-04 compares the values computed in the hub's and in the runner's
checkout, and `tests/platform/test_derived_files.py` fails while a file of its list `DERIVED_FILES` (today
`contracts/VERSION`) exists.
A committed value was rewritten by every change of `contracts/` and conflicted with every other such pull request.

- `agent-core/contracts/` is the single source: `api/`, `ws/`, `guest/`, `mcp/`, `ops/`, `events/`,
  `credentials/`, `audit-actions.json`, `vectors/`, `VERSION` (sha256 over all files in sorted path order,
  regenerated by `make contracts-version`, checked by a test).
- `agent/contracts/` is a copy updated by `scripts/sync-contracts.sh <agent-core checkout>`; a test recomputes
  the hash and compares it with `VERSION`; the E2E orchestrator refuses to start if both checkouts differ (CON-04).
- Both repos validate: request/response fixtures, recorded live messages from integration tests (the hub test
  client and the runner's hub client run a schema-validating transport in tests), MCP tool inputs/outputs, guest
  control messages, journal records.
- Crypto: the Python generator writes `contracts/vectors/*.json`; Python and TypeScript tests reproduce and open
  every vector (CON-02); negative vectors cover every error code of `04-crypto.md` §8.

## 5. E2E setup

### 5.1 Orchestrator

`agent-core/e2e/platform/orchestrator/` (Python, stdlib + httpx) starts and stops, per run: a PostgreSQL 16
cluster, the hub (`python -m agent_hub` after `agent-hub migrate`), the doubles from the agent checkout
(`AGENT_RUNNER_SRC`), one or two runner instances with separate `AGENT_RUNNER_HOME`, and an egress-logging
HTTP(S) proxy.
Playwright (`e2e/platform/playwright.config.ts`) runs the specs; the specs call the orchestrator
through a small local control API (create invitations via CLI, switch double scenarios, cut connections,
advance fake clocks, read the hub DB for zero-knowledge checks).

### 5.2 Topologies and hermetic rules

| | T1 | T2 |
|---|---|---|
| Hub, PostgreSQL, browser, orchestrator | runner device | second device |
| Runner(s), Lima VMs, doubles | runner device | runner device |
| Network | loopback + Lima host gateway | LAN direct between the two devices; never through public tunnels |

- Claude Code in VMs: model upstream of the gateway = model double on the runner device, reachable from the
  guest on its loopback through a reverse SSH tunnel of the orchestrator (ADR-034; the guest OS's own NTP and DNS to
  the device's resolvers are the only other VM traffic the egress check allows); GitHub API/web URL of the runner =
  GitHub double; IMAP/SMTP = mail double; login CLI = login-CLI double.
- Every process gets an allow-list environment; `HTTPS_PROXY`/`HTTP_PROXY=http://127.0.0.1:9` with `NO_PROXY`
  limited to the doubles and the hub, so any unexpected egress fails immediately (Spike C rule); VM nftables
  additionally restrict the `platform` user to the double addresses in test images.
- Scenarios are deterministic: model double scenario per test (`e2e/platform/scenarios/e2e-NN*.json`), fixed IDs
  where the API allows client IDs, fake clocks for expiry tests, `--repeat-each=3` stability run in M3.
- Artefacts per run: Playwright traces and videos, asciicast files, double journals, hub DB dump (`pg_dump`
  of the test database – contains only test data, scanned for secrets before archiving), runner and guest logs.
- Golden image for tests is built once per run from `images/golden.yaml` and cached by version string; a
  cache hit skips the build.
  The warm pool is filled before timing-sensitive tests.

### 5.3 Acceptance test "< 10 s" (PERF-01, PERF-02, part of E2E-06)

Measured value: `session.first_working_at − task.created_at` from the hub database (hub clock both ends).
Preconditions: runner device idle apart from the test, golden image present, pool filled to the configured size
(PERF-01) or forced empty (PERF-02), new organization per run (first task of a new org/workgroup).
Pass: every
run < 10 s and p95 < 10 s; results with the per-transition breakdown (`session_transition`) are written to
`artifacts/perf-time-to-working.csv`.
Failure blocks M1 acceptance.

### 5.4 Browser specifics

Chromium only (virtual authenticator); PRF enabled by default, PRF-less and second-authenticator variants in
E2E-30; mobile emulation for E2E-29; web coverage collected in all E2E specs and merged into the web gate.

### 5.5 Cleanup

Each run deletes its VMs (`limactl delete -f` for names with the run prefix), stops clusters and removes
temporary homes; a final check lists leftover VMs and fails the run if any exist.

### 5.6 Export/restore disaster-recovery test (E2E-33)

After E2E-01, -06, -21, -25: `agent-hub export --org <id>` for every org → fresh database → `agent-hub migrate`
→ restore → hub restarted on the restored database.
Asserts: identical log heads, event counts and hashes per
scope, audit head and checkpoint verify; browser and runner reconnect with their stored cursors and verified
heads without `log_rollback`/`log_fork`; a follow-up prompt works; `rebuild-projections --check` and
`audit verify` pass.
Store wipe: the runner's store is deleted (identity kept); the first new outbox item is
`last_origin_seq + 1`, delivered prompts are not delivered again, and a follow-up prompt is answered (DR-01).

## 6. Live tests

- Marker `live` (pytest) / tag `@live` (Playwright); never part of `make platform-ci`; run manually or nightly on
  the runner device with `e2e/platform/run.sh --live`.
- Secrets only from the local keychain or environment of the operator; never written to files in the
  repository, logs or artefacts (secret scan over artefacts after every run).
- Cost cap: the run aborts when the OpenRouter key's daily usage (`/api/v1/key`) grows by more than USD 1.00.
- Claude subscriptions: only the current access token of a profile chosen by the operator is read; no refresh,
  login, logout or keychain change; profiles excluded by the operator are never used; LIVE-03 hashes profile
  files and keychain metadata before and after and fails on any change.
- GitHub: dedicated test account and private test repository configured via `AGENT_LIVE_GITHUB_*`; cleanup at the
  end and on failure (close PR, delete branch).

### 6.1 Shared browser tests on the running systems

The specs of `web/e2e/shared/` are written once and run in `ci` (the suite of `web/playwright.config.ts`) and against `dev`, `stg` and `prd`.
A test belongs there when it only reads, needs no sign-in, passkey, double or test data, and the running system shows the same.
Every other spec runs in `ci` only.

- **Where a spec runs**: `web/test-environments.json` has one line per shared spec with the places `ci`, `dev`, `stg` and `prd`.
  A new line has `ci` true and the others false; switching a running system on is a reviewed change of one value.
  A run takes a shared spec without its line as `ci` only, and the light check fails.
- **The run**: `E2E_RUN_ENVIRONMENT=dev npx playwright test -c playwright.environments.config.ts` in `web/`, after `npm ci` and `npx playwright install chromium`.
  The environment has no default; the run uses no hub of its own, no database, no double and no credential.
  Exit code 0: every test passed; 1: a test or the log failed; 3: nothing is switched on, so nothing was checked.
- **What it may send**: the reads (GET, HEAD) of `web/allowed-requests.json`, to the origin of the environment only.
  The request guard (`web/e2e/fixtures/environment-guard.ts`) checks every request, also each hop of a redirect, before it leaves.
  Another host, a write, an unlisted path, a WebSocket, an event stream or a connection of the test code is blocked, logged and fails the test.
  The browser runs behind a local proxy that refuses everything, so a request that bypasses the guard, for example of a worker, ends there and fails the test too.
  WebRTC and WebTransport, which such a proxy does not carry, are switched off in every page; a page that opens one fails the test.
- **Its pace**: a run sends at most 20 API requests (`/v1/`) in any 60 s, below the hub's limit of 30 a minute for an anonymous source; in `ci` it has no pace.
  It waits before a test only, until there is room for the API requests the test may send: 3, or the number its `topic(...)` names; one more is blocked and fails the test.
  The wait is in `waited_ms` of the `test` record, not in its `duration_ms`, not in a request's times and not in the timeout of the test.
  Each further 20 requests take a minute, so all shared specs together send at most 45.
- **The log**: JSON lines on stdout with the types `run`, `test`, `step`, `request`, `console` and `error`.
  Each request has its waiting time (`wait_ms`); values that may be secret are removed.
  The log is all a run keeps: no trace, no screenshot, no page of a failed test and nothing a test prints.
  The run crosses the internet, so it logs the times and asserts no limit; the limit of 100 ms is measured at the hub (ADR-1191).
- **Topics**: every shared test names its area, its group and a label with `topic(...)`; `web/live-topics.json` is the ordered catalogue of areas and groups.
  The label says to an operator what works, in English and in plain words, with at most 60 characters.
  An area has at most 10 groups and a group at most 10 tests.
  The `test` record carries `topic` with `area`, `group`, `label` and `order` (position of the area × 1000000 + of the group × 1000 + of the test, each counted from 1).
  The position of the test counts the tests of the run, so it moves when only some files of a group are switched on.
- **A new shared test**: import `test` and `topic` from `../fixtures/environment.ts`, name its topic, add the line of a new file and the paths it reads.
  The lint rules of `web/eslint.config.js` name the modules a shared spec may import.
  `web/tests/build/live-check.test.ts` checks the lists and the topics without a browser, `web/e2e/environment-run.spec.ts` proves the run against local servers.

## 7. Execution on the work devices

- Command: `make platform-ci` (each repo)
  - Where: any work device
  - Content: lint-free build, unit/integration tests, coverage gates, contract tests, migrations, web Vitest + Playwright component tests
- Command: `make platform-test-affected [SINCE=<rev>]` (agent)
  - Where: any work device
  - Content: the tests the change since `SINCE` (default `HEAD^1`, the branch before a merge commit) touches, plus the top-level tests (`scripts/affected_tests.py`), and `make platform-web-check` (`npm run build:check`: the release checks of the web build with the first-load budget) when `web/` differs from `SINCE` or from where the branch left `WEB_BASE` (default `origin/develop`;
    a revision git cannot resolve runs it as well); which of them run, and how, says [`images/harness/topics/tests.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) (HOT-43)
- Command: `make platform-ci-linux` (agent)
  - Where: runner device
  - Content: Linux-only guest tests inside the `guest-ci` VM, coverage copied back and combined; the web build of the runner device (macOS) compared with the one of the VM below another directory: equal build hash or red (06-web.md §10.3, HOT-18)
- Command: `e2e/platform/run.sh --topology t1`
  - Where: runner device
  - Content: E2E-* (T1/both), ATK-*, PERF-*
- Command: `e2e/platform/run.sh --topology t2 --runner <ssh target>`
  - Where: second device
  - Content: E2E-* (T2/both) with the runner on the runner device
- Command: `e2e/platform/run.sh --live`
  - Where: runner device
  - Content: LIVE-*

- Prerequisites: Lima ≥ 2.3, Node LTS (24 for CI parity; 26 allowed locally), Python 3.12, PostgreSQL 16,
  Chromium installed by Playwright, tmux, jq.
  Remote non-interactive shells must put the package manager's
  binary directory in `PATH` first.
- Parallel runs: each run has a run prefix for VM names, its own ports and homes; the orchestrator refuses to
  start if the configured VM memory budget of the runner device would be exceeded (same rule as the runner:
  sum of VM memory ≤ budget).
- Installations on work devices are recorded in the workspace-internal operator notes `docs/host-*.md` required by
  `PROJECT.md`.
  These notes name concrete machines and are **never** copied into the public repositories; anything
  that goes into the repositories names devices by role only.

## 8. CI definitions

All jobs run on GitHub-hosted runners (this repository is public: its required checks run on GitHub Actions,
[ADR-552](../adr/552-tests-of-public-repositories-run-on-github-actions.md)); every job stays under ten minutes: a
suite that takes longer runs as a matrix of shards (`scripts/pytest_shard.py`, `PYTEST_SHARD=<index>/<count>`, the
tests of every test file on one shard, except that the job `runner` of `platform-runner` deals a file above
`PYTEST_SHARD_SPLIT` out in pieces of its tests to several shards, the files dealt out by their measured seconds in
`tests/platform/shard_seconds/` (one file per test file), the longest first to the shard with the fewest seconds, and with
`PYTEST_SHARD_REPORT` the measured seconds per test file in the job summary and in the git-ignored run artifact
`shard-times.json`), a shard and the other test jobs have at most 9 minutes (the legacy shards of `test`
at most 7)
and the job after them at most 2, and a newer run of the same pull request (a newer head) or of the
same branch cancels the older run in the same workflow, on `develop` as well (ADR-957).
Only the current commit counts for release.
The guard keeps at most one waiting run per pr group: one group per pull request, keyed by its number, and a fallback group keyed by head repository and branch for a completed run that names no pull request (docs/a38-guard.md).
This repository itself runs no guard since ADR-871
phase 3; that sentence holds for the repositories of the rule that install it.
A shard of `tests/platform` collects only its own test files below a directory argument (`pytest_ignore_collect` of `scripts/pytest_shard.py`), because each of its xdist workers would otherwise import and rewrite the whole suite before its first test.
The report of a shard is kept also of a shard that ran out of time, without the mark `complete` its finished run writes, and its seconds of a file still running then are a lower bound.
When the table is renewed (`python3 scripts/pytest_shard.py <table> <report>...`), such a report only raises the entry of a whole file, and a file split in pieces is renewed only from the complete reports of all its pieces of one plan.

The next paragraph holds for a task in the working mode `coordinator` as well ([ADR-1478](../adr/1478-coordinator-light-checks-on-push.md) as amended on 2026-12-24); the code of its former start on push runs only while the switch `coordinator_light_on_push` is on.

No CI before Review 1 ([ADR-902](../adr/902-no-ci-before-review-1.md)): no light check
starts on an ordinary pull request before the Review 1 of its current head.
The reviews of this repository are records, so on that record the hub itself (its job `prflow.dispatch`)
then dispatches `platform-pr-check` and `platform-static` for that head, whatever the change touches, on a draft as well ([ADR-1921](../adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md)).
The gate `ci after review 1` (`ci-after-review-1.yml`) starts on a new Review 1 comment or by a dispatch with the pull request's number (`workflow_dispatch`).
After either start its job itself checks that a defect-free Review 1 comment names the current head, and only then dispatches the same two workflows, on a draft only with the label `ci`.
On a draft that label is set before the comment, since setting it later starts nothing on GitHub by itself; then only a dispatch of the gate starts them.
A dispatched job whose head moved fails in its first step.
Only
the release pull requests and the pushes of `develop`, `staging` and `main` run them without it: a release pull request
`develop` -> `staging` or `staging` -> `main` ([ADR-758](../adr/758-three-environments-each-follows-its-branch.md)) of
this repository takes both from the push run of its head's commit, which runs on every commit of `develop` and `staging`, also while the pull request is a draft or has a merge conflict, since the light jobs check no draft and no label ([ADR-957](../adr/957-fewer-ci-runs-per-head.md)).
One more kind is added since 2026-12-27: a pull request no task leads gets them from the hub without a review ([ADR-1921, amendment of 2026-12-27](../adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)).
In this repository the reviews are records, so what the paragraphs above say of a Review 1 comment, of the gate `ci after review 1` and of the label `ci` is the process of a repository whose reviews are comments.
Here the hub starts both light workflows itself once it stored a clean Review 1 record of exactly the head, on a draft as well, and the label `ci` starts nothing ([docs/a38.md](https://github.com/DFXswiss/agent/blob/develop/docs/a38.md#review-records), "CI").
A pull request here becomes ready once its reviews are clean, its light checks are green and `heavy test rows` is green, which is no light check and holds, without a commit status, until each heavy run the change touches has a renewed row ([ADR-3478](../adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md) point 9).
Without a verdict on the rows it does not become ready either.
Before every merge of the release pull request `staging` ->
`main` the heavy tests have fresh results and every endpoint a fresh response time in the two lists at its head, together with a release review and the Cloudflare security review
(the A38 test and review protocol, `docs/a38.md`, [ADR-1065](../adr/1065-a38-test-and-review-protocol.md), [ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).
The heavy
suites (`test`, `platform-runner` with `platform-guest-linux`, `platform-web`, `platform-web-e2e`, `platform-hub-volume`) run only on an
explicit manual start: `gh workflow run <workflow>.yml --ref <branch>` (Actions -> the workflow -> Run workflow).
The branch is that of an open pull request, `develop`, `staging` or `main`; every other one is refused ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md) point 9).
They
have no `pull_request` trigger: no pull request event, no label, no ready for review, no Review 1 comment, no push and
no schedule starts them or a gate job of them ([ADR-863](../adr/863-heavy-suites-only-by-manual-start.md)).
The newest head of `staging` is no exception, and no release needs a heavy run on its head ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).
Nothing is
held, so nothing is released: `scripts/review_hold.py` only answers `released=false` to a workflow file from before
ADR-863 that still runs its gate.

Since ADR-871 phase 3 no guard and no lifecycle run in this repository: Draft and Ready are the author's, and the
approval gate's `agent/approval` judges A38.
Until the gate has posted `agent/approval` on this repository's pull
requests into `develop` (not yet on 2026-12-12), nothing judges A38 there: the person who merges checks the review
comments valid for the head and its light checks by hand (ADR-871, phase-3 addendum).
Auto-merge (ADR-695) and every merge of the platform require the workflows and checks that `lifecycle` of
`.github/pr-guard.json` names, `check` of `platform-pr-check` and `static` of `platform-static`; the release gate judges every job of the runs of both light workflows (ADR-1921).
A required workflow or job without a run for the head is missing, and a skipped, cancelled or running one does not pass.
The hub dispatches both for every ordinary pull request, and a release pull request takes both from the push run of its head on every commit.
A draft gets no run of `platform-pr-check` until the hub dispatches it, which needs the defect-free Review 1 record of its head and no label, so its author marks it ready only after both.
The flow of a pull request into `develop` of this repository: defect-free Review 1 record, green light checks, the heavy runs the change owes, one push that changes nothing but the CSV files with their rows, light checks and a green `heavy test rows` at that head, Ready ([ADR-3478](../adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
This flow names the checks; whether Ready also waits for Review 2 is in [the A38 method](../../a38.md#which-reviews-ready-and-a-merge-need).
Such a push keeps Review 1; a change that owes no heavy run needs no push, and its verdict is green at once.
A light check that does run for a head and is not green keeps
`agent/approval` red, since every check of the head must be green; the gate does not require that the light checks ran
(ADR-871, follow-up 9).
A fork's pull request gets no CI from the gate, and no workflow approves a held run of it.
`tests/platform/test_ci_start_rule.py` enforces the rule for every workflow.

The organization shares 20 concurrent GitHub-hosted jobs (Free plan) with its other repositories, so a pull request
starts only the jobs that decide something about it: `platform-static`, which the hub dispatches for every ordinary pull request (a release pull request takes it from the push run of its head on every commit), and
`platform-pr-check`, two parts on runners of their own and the required job `check` after them, which runs no test and is green only when every part is green.
Beside the parts its first job `earlier results` takes an earlier result of the commit off for seconds; it and `check` alone hold a token that writes and run nothing of the branch.
Its part `platform tests` runs the fast consistency tests of `tests/platform/light-consistency.json`, and its part `web checks and release build`, when the change touches what the release build reads, also the release build checks of the web client (`npm run build:check`, the check of `make platform-web-check`).
For a feature PR that changes what they read, `platform-pr-check` runs the web consistency and UI tests and the static checks of the web client and E2E harness (`make platform-static-web`); for any other it runs only the Python checks of the E2E harness ([ADR-2546](../adr/2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md)).
A release branch push runs only light checks ([ADR-1998](../adr/1998-only-light-checks-run-automatically-on-a-push.md)): `platform-pr-check` the JSON and Markdown checks, the Python lint and types and the platform consistency checks; the web release build checks run there only on a dispatch and in the merge queue.
The jobs `web`, `vitest` and `e2e static` of `platform-web.yml` run those commands as well, and the release into `main` needs their fresh results ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).
The check of the launcher (`make launcher-check`) runs in no automatic job, so a broken launcher is no longer seen on a pull request: the job `e2e static` runs it, started by hand, and the row of its run in `docs/platform/test-results.csv` documents the last result.
The four pytest workers take whole files in descending order of measured cost from `tests/platform/shard_seconds/` so the slow repository scans can start early.
The order changes no test selection, including the individual node IDs in the light list.

A manual run of `platform-runner` tests everything: its job `plan` (`scripts/ci_plan.py` over `plan` of
`scripts/affected_tests.py`, #621) selects the whole suite, the guest tests and the whole gate for an event that is no
pull request.
The one exception is a storage comparison, a manual run with the input `storage_comparison`: `plan` then selects only the test files it names, each twice on the same commit, in a part `disk` (the test database on `/mnt`, as in every run) and a part `tmpfs` (the test database in the runner's memory).
They run in the job `realhub`, which runs the command of a shard with as many workers, so a test marked `timing` runs in no part of the comparison (ADR-3753).
An input of blanks alone fails in `plan`.
Every limit holds in both parts, and the run never counts as a result of the suite: `combine` fails without the shards, no commit status is posted, and no run of `heavy-results.yml` enters its reports.
Its red check runs stay on the commit it ran on, so that commit is never a pull request's head.
Each part ends with `scripts/slow_statements.py`: per `hub.statement` line of its tests the hub's time, the server's own time for the same statement, the CPU and I/O pressure and the time the garbage collector held the process.
The server's time is `n/a` where the two cannot be compared: a name of the hub that is no text of the server (a savepoint, a wait of a pipeline), and an `executemany`, which the hub times whole and the server logs row by row.
A server's statement beside no such line is SQL of the tests' own connections, one within the budget or part of an `n/a`, and is not counted as slow.
The part `tmpfs` does not measure the flush of a `COMMIT` to a disk; the hub's own measurement in operation does ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md)).
The shards deal out the test files by their measured seconds (`SHARD_SECONDS`, 180 measured worker-seconds of
`tests/platform/shard_seconds/` for the two workers of a shard, `SHARD_WORKERS`: 90 per worker, as each of the four
workers held when a shard of 360 took at most about 360 s of tests on the slowest GitHub runner seen, about 1.0 s per
worker-second on 14 December, 504 s with the longest setup seen, 7 % below the 9 minutes).
`plan` computes their count on every run, the fewest that keep each within that limit, a file the table lacks at the
shard plugin's default (`whole_suite_shards`, at most `MAX_SHARDS`), so new test files raise it without a change of
the scripts.
A test file that alone holds more than the limit runs in pieces of its tests in as many shards (`PYTEST_SHARD_SPLIT` of
the job `runner`, `deal` of `scripts/pytest_shard.py`), so no shard holds more than the limit, and the log of `plan`
names it (ADR-552).
`combine` checks that every module of the gate is in the coverage data (`scripts/ci_plan.py measured`) and enforces
100 %.
A manual run of `test`
runs the four legacy shards and `pytest` with `fail_under`.
The selection of `plan` for a pull request (the
tests of the changed packages and every test that uses a changed module) is still what the platform CI runs for a
pull request (`scripts/agent_ci_check.py`, [ADR-817](../adr/817-ci-never-queues-for-hours.md)).

- Workflow: `platform-pr-check.yml`
  - Trigger: dispatch by the hub on the Review 1 record of the head, or by the gate `ci after review 1` on its Review 1 comment, only for an open PR of this repository into `develop` (inputs `pr`, `head`; a moved head fails the first step, ADR-902); push to `develop`, `staging` or `main`, whose run of the head's commit is the release PR's (ADR-957); manual
  - Trigger: `merge_group` of the merge queue of `develop` (`branches: [develop]`) where its ruleset requires one, on the queue's branch `gh-readonly-queue/develop/...` that holds the merge result; the first step accepts no other branch ([ADR-1458](../adr/1458-a-merge-queue-checks-every-merge-into-develop.md))
  - Jobs: the parts run on runners of their own ([ADR-1998](../adr/1998-only-light-checks-run-automatically-on-a-push.md), amendment of 2026-12-24 on runners of their own).
    The `timeout-minutes: 10` of every job is a safety net against a hung job, not the budget; the default CI budget of 10 runner-minutes in total per event is held by the measured running time of all automatic jobs (`docs/ci-runner-budget.md`, held by `tests/platform/test_ci_budget.py`).
    `platform` (`platform tests`) runs the JSON, Markdown and platform consistency checks on every event; `web` (`web checks and release build`) the web consistency, UI and E2E static checks and then the release build checks, on one runner with one setup and one `npm ci`.
    `begin` (`earlier results`) starts beside the parts and takes an earlier result of the same commit off within seconds ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md) point 6).
    `check`, the required check of the pull-request lifecycle (ADR-863), starts after these three jobs and is green only when each of them is green; one that is missing, skipped, failed or cancelled makes it red.
    Only `begin` and `check` hold a token that writes, and neither checks out, installs or runs anything of the branch; `platform` and `web` judge, `platform` hands its results to `check` as outputs, and `check` posts every one of them (`tests/platform/test_ci_token_apart.py`).
    For a push to `develop` it also posts the result as the commit status `light checks of develop`, which `auto-release-pr.yaml` posts `pending` on a head for which no run goes or has finished.
    So the release pull request shows such a head as not passed ([ADR-957](../adr/957-fewer-ci-runs-per-head.md), addendum "Every head of develop gets its light result", with the exceptions under "Limits").
    No part stands skipped, since the release gate judges every job of a light run: `web` runs on every run and decides in its second step whether the run needs its work.
    A push and a dispatch on `staging` do not need it: the part says so in one line and ends green within seconds, without checkout or Node (ADR-1998).
    Its web checks and its release build checks each compare with the merge base with `develop` over their own paths ([ADR-2546](../adr/2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md)), with one merge base for both; the release build checks run `npm run build:check` on the `node_modules` the web checks installed.
    The check of the launcher (`make launcher-check`, ADR-2020: format, vet, its Go tests and its darwin build) runs in no automatic job ([ADR-1998](../adr/1998-only-light-checks-run-automatically-on-a-push.md), amendment on runners of their own), so a broken launcher is no longer seen on a pull request.
    The one guard of `tests/platform/launcher` that reads its build is skipped in the platform tests (`LAUNCHER_CHECK=skipped`, `tests/platform/launcher/source.py`), since no light job builds the launcher.
    A dispatch on `staging` runs what the push run of `staging` runs, the platform consistency tests alone: the release gate counts it as the `check` of that head and requires the fresh results of the jobs of `platform-web.yml`.
    A dispatch on `develop` or `main` runs every part.
    Each part says its time last and warns when it took more than 7 minutes; the part `web` prints the output of each of its two checks in a group of its own and fails unless both passed.
    `platform` also runs the static checks of `platform-static.yml` with its one setup, on every event, after its install of the platform, platform-test and login extras and before the platform consistency tests ([ADR-2775](../adr/2775-caches-of-the-light-checks-and-the-budget-of-the-event.md)).
    `platform` also judges the two lists of the release gate with `scripts/list_checks.py` after its tests, on a feature branch and on `develop`; `check` posts the statuses `heavy results check`, `response times check` and, on a feature branch, a final `heavy test rows` ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early)).
    On `develop` every row that would hold the release fails it; on a feature branch only what the change itself brings does.
    On a dispatch `check` posts the commit status `platform-static / static (workflow_dispatch)` of the static checks, their result; a failure of them fails `platform` and so `check`.
    When a run repeats an earlier one on the same head, `begin` replaces the earlier result by `pending`, and `check` does so when it is repeated without `begin`.
    `check` warns when the whole event passes 540 s of the 600 s of the budget: the jobs of its run, the run of `platform-static` for the same head and event, and the longest measured other automatic work of the event ([ADR-2775](../adr/2775-caches-of-the-light-checks-and-the-budget-of-the-event.md)).
    The parts `platform` and `web` keep the installed Python environment in a cache, which `platform` saves and `web` only reads, and `platform` also keeps mypy's cache, under the scope rule of [ADR-2775](../adr/2775-caches-of-the-light-checks-and-the-budget-of-the-event.md).
- Workflow: `platform-static.yml`
  - Trigger: dispatch by the hub on the Review 1 record of the head, or by the gate `ci after review 1` on its Review 1 comment, only for an open PR of this repository into `develop`, whatever it changes (ADR-1921; inputs `pr`, `head`;
    a moved head fails the first step, ADR-902); push to `develop`, `staging` or `main` (no paths filter), whose run of the head's commit is the release PR's (ADR-957); manual
  - Trigger: `merge_group` of the merge queue of `develop` (`branches: [develop]`) where its ruleset requires one, on the queue's branch `gh-readonly-queue/develop/...`; the first step accepts no other branch ([ADR-1921](../adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), [ADR-1458](../adr/1458-a-merge-queue-checks-every-merge-into-develop.md))
  - Jobs: `static` runs its fail-closed head check and one shell step and ends within seconds, without checkout, setup or commit status ([ADR-2775](../adr/2775-caches-of-the-light-checks-and-the-budget-of-the-event.md)).
    Its checks, `make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint` on Python 3.12 after the platform, platform-test and login install, on every event the same ([ADR-1998](../adr/1998-only-light-checks-run-automatically-on-a-push.md)), run in the part `platform` of `platform-pr-check.yml`, whose job `check` posts their commit status.
    The lint and type checks include Ruff, migration checks and mypy, as in the A38 job `platform-static` of `.github/a38.json`.
    The workflow keeps its triggers, its condition and its job name, so the gate, the hub, the CI controller, `.github/pr-guard.json`, the rulesets of `staging` and `main` and the release gate still find a passed run of it on each head.
- Workflow: `platform-runner.yml`
  - Trigger: manual on the branch of an open pull request, `develop`, `staging` or `main` ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md) point 9, ADR-863), and called by `heavy-results.yml`, which a person starts ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md))
  - Jobs: `plan` (4 minutes): what the run tests (`scripts/ci_plan.py platform`: everything); `runner`: as many shards of `tests/platform` as `plan` computes (9 minutes each), on ubuntu-24.04 like `guest-linux` (on Ubuntu 26.04, which `ubuntu-latest` gave the shards on 8 December, the Chromium packages took a shard's whole 9 minutes),
    two xdist workers each (`SHARD_WORKERS`; four until the release suites of staging 43e2a805 pushed hub statements past their 100 ms budget), service `postgres:16` (port 55432,
    `AGENT_HUB_TEST_POSTGRES`) for the hub tests, ephemeral PG clusters for the runner tests, Node 24 with `npm ci --prefix contracts` for the contract harness, the OPAQUE binding `native/opaque` built in each shard (wheel cached under the hash of `native/opaque`, so no job waits for a build job), Chromium for the mailbox suites, `.coveragerc-platform`,
    every test but those marked `linux`, `live` or `timing` and those of `tests/platform/tool/realhub` (`--ignore`; the shard plugin deals them to no shard, `pytest_shard.REALHUB`, and the shard count leaves them out), uploads `.coverage.*`;
    `realhub`: the tests of `tests/platform/tool/realhub`, which serve a hub, the agent tool and device doubles in one test process, in the parts `plan` computes
    (`realhub_parts`: their files dealt out by `tests/platform/shard_seconds/` within `REALHUB_SECONDS` of 180 worker-seconds, a shard's 90 per worker times two, so a part takes no longer than a shard; no file of that directory may hold more: `test_affected_tests.py` fails for one, and the log of `plan` names it to be split),
    two xdist workers each beside the service, with the setup, service, observability and markers of a shard (in a shard four such processes beside PostgreSQL on four CPUs made hub statements wait for a CPU, run 51161075853), a part that collects nothing fails as a shard does, uploads `.coverage.*` as `coverage-runner-realhub-<part>`;
    `guest-linux` (the reusable `platform-guest-linux.yml`); `combine`: runs unless cancelled and fails when a job it needs did not pass, otherwise downloads its own coverage artefacts
    (`coverage-runner-*`, the parts of `realhub` among them, `coverage-guest-linux`, never those of `test.yml` in the same run of `heavy-results.yml`), combines with path mapping, checks that every module of the gate is in the data (`scripts/ci_plan.py measured`) and enforces 100 % over everything. macOS is not needed:
    the macOS code paths run on Linux with injected tools;
    `cancelled` (2 minutes): needs `combine`, runs in every dispatched run (`always()`), holds only `contents: read` and `statuses: write`, and posts `error` (`cancelled`) for the suite's status only when its aggregator ended `skipped` or `cancelled` after a cancel ([ADR-2111](../adr/2111-dispatched-runs-report-a-commit-status.md), amendment of 2026-12-23).
- Workflow: `platform-guest-linux.yml`
  - Trigger: `workflow_call` from a run of `platform-runner.yml`, manual
  - Jobs: `guest-linux`: ubuntu-24.04, root via sudo, Landlock/systemd/nftables tests (marker `linux`), uploads `.coverage.linux.*`;
    `linux-root`: ubuntu-24.04, root via sudo, the tests with that marker outside of `tests/platform/guest_linux` (the terminal over a real sshd and tmux, the installation block for a new user), with PostgreSQL and without coverage
- Workflow: `heavy-results.yml`
  - Trigger: manual only, by a person
  - Jobs: `commit` fixes the tested commit of develop; one call per heavy suite and of `platform-hub-volume.yml`; one hosted job at a time.
    `enter` enters the reports in `docs/platform/test-results.csv` without a write right, with the skips of the tests marked `timing`, which no suite starts and pytest reports there (ADR-3753).
    `open` runs no code of that commit, checks the file and opens the pull request with it (CONTRIBUTING, "Heavy test suites").
- Workflow: `due-tests.yml`
  - Trigger: manual only, by a person or on a person's order, on a pull request only after Review 1 and green light checks of the head ([ADR-3478](../adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md))
  - Input: the optional input `runs` ([ADR-2968](../adr/2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md))
  - Branch: a run is started on the branch of the pull request itself; the first step refuses a ref that is not the head branch of an open pull request of this repository, also when GitHub gives no usable answer ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md))
  - Jobs: `due-tests` (360 minutes) names the heavy test runs with `scripts/due_tests.py select`, prepares what the workflows of their suites prepare, starts them one after the other with `scripts/due_tests.py run` and publishes the lines for `scripts/due_tests.py enter`; it commits nothing and posts no commit status
- Workflow: `platform-heavy-results-check.yml` (`heavy results check`)
  - Trigger: manual only, by a person on `develop` who wants the same head judged again; it holds nothing, while `check` of `platform-pr-check` judges both lists by itself and holds this merge ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early)); on any other branch it fails
  - Jobs: `check` (3 minutes) reads `docs/platform/test-results.csv` and the source of the tests at the head of that release pull request with `scripts/heavy_results_check.py --commit`, starts no test,
    and posts the commit status `heavy results check` on that head, which no ruleset requires
- Workflow: `platform-release-gate.yml` (`release gate`)
  - Trigger: the release pull request `staging` -> `main` (opened, reopened, new head), a person's re-run, and one dispatch of `auto-release-pr.yaml` on `staging` for the pull request it opened, with the input `pr`, nothing else ([ADR-1065](../adr/1065-a38-test-and-review-protocol.md) section 13, [ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 15)
  - Jobs: `gate` judges the light checks, the items `heavy results` (the same script at the head of that pull request) and `response times` (`scripts/response_times_check.py` at that head) and the two review records, and posts the status `release gate`, which the hub's merge into `main` waits for and no ruleset requires; it starts no suite and no measurement
    A dispatched run judges only the open pull request into `main` from `staging` of this repository whose head is its commit; with any other number it sets `release gate` of its commit to `pending` and ends red.
    An administrator of the organization may approve the release past a gate that failed, is missing or still runs ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 12).
    A suite with an aggregator (`test.yml`, `platform-runner.yml`, `platform-web-e2e.yml`) ends with the job `cancelled`, which runs in every dispatched run and, when the run was cancelled before the aggregator started, posts `error` (`cancelled`) for the suite's status ([ADR-2111](../adr/2111-dispatched-runs-report-a-commit-status.md), amendment of 2026-12-23).
- Workflow: `platform-release-source.yml`
  - Trigger: every PR to `staging` or `main` (opened, reopened, new head, edited; not ready for review), and the dispatch of `auto-release-pr.yaml` on the head branch of each release pull request it opens, with the input `pr`, since GitHub holds the `pull_request` run of a pull request the workflow token opened ([ADR-943](../adr/943-release-pull-request-within-seconds.md), addendum)
  - Jobs: `source`: reads the facts of the pull request fresh from GitHub and fails unless the pull request is open and a release pull request of ADR-758 - into `staging` from `develop` of this repository, into `main` from `staging` of this repository, opened by the release automation (`github-actions[bot]`, `auto-release-pr.yaml`) -
    and its head is still the commit the run checks (a dispatch also runs on the head branch itself);
    only then it checks out that head without credentials and runs `scripts/release-ancestry.sh`, which fails when head and base have more than one merge base (GitHub would judge the pull request against one of them and may report a false conflict, DFXswiss/app#1854) or, into `main`, when `main` has a commit outside the `staging` head that is no release merge of `staging`;
    a dispatched run then posts its result as the commit status `release source branch` on that head, because GitHub does not evaluate the check run of a dispatched run for a required check;
    a run whose head a newer one replaced is outdated and does none of this: it posts that status as `pending` on its older head and ends without a red result ([ADR-943](../adr/943-release-pull-request-within-seconds.md), addendum of 2026-12-29);
    a run whose pull request is merged at the head it checks ends the same way, with `pending` on that head (addendum of 2026-12-30);
    GitHub starts no `pull_request` run while it reports the pull request as conflicting, so in that state only the automation's dispatch judges the head (without it, a missing required check blocks), and the signal is `auto-release-pr.yaml`, which runs the same script on every push to `develop` or `staging` before it opens or keeps a release pull request and fails its run when it fails
- Workflow: `platform-web.yml`
  - Trigger: manual on the branch of an open pull request, `develop`, `staging` or `main` ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md) point 9, ADR-889), and called by `heavy-results.yml`, which a person starts ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md))
  - Jobs: a heavy suite (4 to 7 minutes measured; ADR-889 cites the runs) of three jobs one after the other, each 9 minutes at most, so the runners' spread in speed fits into each (in one job run 50208265573 was cancelled at 9 minutes, about 35 % slower in every step):
    `web`: Node 24, `npm ci`, `npm run build:check`, `npm run lint`, `npm run typecheck`, `npm run build`; `vitest`: Node 24, `npm ci`, `npm run test:coverage` (Vitest thresholds; one worker per core); `e2e static`: Python 3.12 and Node 24, `npm ci --prefix web`, `make platform-static-e2e-js platform-static-e2e-py` ([ADR-1998](../adr/1998-only-light-checks-run-automatically-on-a-push.md)).
    These jobs hold the web and E2E static checks, the web consistency and UI tests and the release build checks of the web client (`npm run build:check` in `web`) that no push runs, and the release into `main` needs the fresh result of all three.
    The job `e2e static` also runs the check of the launcher (`make launcher-check`) and right after it the guard of its build (`python3 -I scripts/light_consistency.py launcher`), which no automatic job runs since the amendment on runners of their own to ADR-1998; the row of its run `web/static checks of the end-to-end tests` in `docs/platform/test-results.csv` documents the last result.
- Workflow: `platform-web-e2e.yml`
  - Trigger: manual on the branch of an open pull request, `develop`, `staging` or `main` ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md) point 9, ADR-854, ADR-863), and called by `heavy-results.yml`, which a person starts ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md))
  - Jobs: `vitest`, one `shard` per shard of `web/e2e/shards/plan.ts`, and `merge`; `merge` has no row in the result file ([ADR-2663](../adr/2663-one-row-per-heavy-test-run.md)), and what the releases need says ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md)
    - `cancelled` (2 minutes): needs `merge`, runs in every dispatched run (`always()`), holds only `contents: read` and `statuses: write`, and posts `error` (`cancelled`) for the suite's status only when its aggregator ended `skipped` or `cancelled` after a cancel ([ADR-2111](../adr/2111-dispatched-runs-report-a-commit-status.md), amendment of 2026-12-23).
      It has no row in the result file, since it tests nothing.
    - Why shards: in one job every lane, the hubs, PostgreSQL and the instrumented build shared four cores; run 50335808712 ended at its 90 minutes with 78 failures and 502 passed, run 50316507542 with 179 failures.
    - `vitest` (15 minutes): `npm run build:check`, `npm run test:coverage`; uploads the raw Vitest coverage for `merge`
    - `shard` (60 minutes each, one after the other): one runner per shard with its own `postgres:16` container in the host network on 127.0.0.1:55432 (no service container, so no Docker port proxy copies its round trips) and its own hubs: the lanes its projects need, so no lane shares a runner with a lane of another shard
    - A shard names Playwright projects and, for a lane too long for one runner, a part of them (`--shard=i/n`, each part with its own hub and, for a volume lane, its own data set); the time to interactive runs alone with `--no-deps` on a quiet runner.
    - Limits stay those of `playwright.config.ts` on a four-core runner: test and expect timeouts, workers per lane (the formula of `WORKERS`), no retries, `VOLUME_READY_MS`, the page budgets and the 100 ms gates.
    - `node e2e/shards/run.ts <shard>` runs `playwright test` with the shard's arguments and a JSON report; its global teardown (`WEB_E2E_SHARD`) keeps the browser coverage and volume files, and the job uploads them with the report, also after failed tests
    - `merge` (15 minutes; runs unless cancelled, fails when `vitest` or a shard did not pass): `node e2e/shards/merge.ts shards` fails for a shard of the plan without output, for any test of `playwright test --list` of the whole suite that no shard or more than one shard ran, for a shard without browser coverage, and for a failed test.
    - Exempt from browser coverage are the time to interactive and the volume shards: their projects open their pages without the coverage fixture (`WITHOUT_COVERAGE` of `e2e/shards/plan.ts`).
    - Every other shard's coverage must be readable by the merged gate: every `coverage-*.json` an object with its `type` and `data` (a page whose scripts the entry filter drops leaves empty `data`), every source file parseable, and at least one coverage file with coverage data (`coverageState`); only such outputs reach the gate.
    - A volume shard proves its data set only by a `seed-<project>.json` with the data set's `counts` (`validSeed`), the same files that are merged; another `seed-*` file proves nothing, and a `seed-*.json` that is no seed fails.
    - It then runs the gates of a whole run (`e2e/fixtures/gates.ts`, the same function the global teardown runs without shards) over the merged data: the volume gate over every shard's measurements and seeds (a volume shard without a valid seed file fails), the calm-page guard and the merged monocart gate of Vitest and every shard's browser coverage.
    - Wall time: about 5 minutes of setup and up to 55 minutes of tests per shard, then about 5 minutes of `merge`: at most 80 minutes for the run, below the 90 minutes of the single job before.
    - far longer than ten minutes, so never started by a pull request, a label, a schedule or a push (the trigger above: by hand only)
- Workflow: `test.yml`
  - Trigger: manual on the branch of an open pull request, `develop`, `staging` or `main` ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md) point 9, ADR-863), and called by `heavy-results.yml`, which a person starts ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md))
  - Jobs: `shard`: four shards of the legacy suite with coverage (7 minutes each); `pytest`: runs unless cancelled, fails when a shard did not pass, combines the coverage and checks `fail_under`;
    `cancelled` (2 minutes): needs `pytest`, runs in every dispatched run (`always()`), holds only `contents: read` and `statuses: write`, and posts `error` (`cancelled`) for the suite's status only when its aggregator ended `skipped` or `cancelled` after a cancel ([ADR-2111](../adr/2111-dispatched-runs-report-a-commit-status.md), amendment of 2026-12-23).

- E2E, ATK, PERF and LIVE are not in GitHub CI (they need macOS with Lima and nested virtualization); they run on
  the work devices and produce a local CI report (A38 style) attached to the PR.
- The GitHub checks above are the test evidence of a pull request; a session's own test run (`test.run`) does not replace
  them (ADR-552).
  `make platform-ci` (+ `make platform-ci-linux`) stays for a person's own machine.
- PERF-01 is mandatory for every Claude Code version bump and every change
  of the golden image, managed settings, harness, sandbox code or gateway.
  The attack suite (ATK-01..ATK-40) is not (ADR-008, amendment of 2026-12-22): for such a change it runs only when a person orders it.
  A further agent program still needs its own acceptance run, for the program and for every upgrade of it (ADR-021, `images/atk-gate.json`); a change that keeps that program's pin needs none.

## 9. Test data and doubles

- Double: Model double (`agent_doubles.model`, from Spike C)
  - Capabilities: Anthropic Messages API incl. SSE, `count_tokens`, `/api/hello`; scenario steps with `expect`/`reply`/`error`; OpenRouter-shaped extras (`usage.cost`, `provider`, `x-generation-id`) per scenario flag; subscription-mode check of `anthropic-beta: oauth-2025-04-20`; token check per credential kind; journal and `/_double/state`; unknown routes fail.
    Scenario files per E2E test and per ATK attack.
- Double: GitHub double (`agent_doubles.github`)
  - Capabilities: Device flow (`/login/device/code`, `/login/oauth/access_token` with `authorization_pending`, `slow_down`, `expired_token`, `access_denied`); REST subset used by `03-api.md` §9: `GET /user`, `GET /user/installations` + repositories, `GET /user/repos`; personal tokens without the App (refused the installation routes with `403`, `X-OAuth-Scopes`;
    KOR-27), `GET /repos/{o}/{r}`, tarball, refs (get/create/update fast-forward), Git Data API (blobs, trees, commits), pulls (create/list/get/files), issue comments (create/list); in-memory repositories seeded per test; fault injection: 5xx, 429 with `Retry-After`, secondary rate limit, slow responses; journal of all calls.
- Double: Mail double (`agent_doubles.mail`)
  - Capabilities: SMTP receive (for test fixtures), IMAPS/IMAP with INBOX and a `\Junk` folder, LIST flags, SEARCH by sender, FETCH; TLS with a test CA; journal.
- Double: Login-CLI double (`agent_doubles.login_cli`)
  - Capabilities: Mimics `claude setup-token` as recorded at the golden's pin (KOR-21): hands `BROWSER` the localhost-redirect URL and draws the code page link on its screen, as the real program does;
    draws like the real program (cursor positioning instead of spaces, frames overwritten cell by cell, spinner, raw input mode), shows its input field only after a delay and drops what is typed before, keeps running after a refused code ("OAuth error … Press Enter to retry"), shows the token and ends by itself shortly after;
    auth-page double serves the e-mail form, sends the magic link via the mail double (optionally into Junk), renders an "Authorize" page and a code page.
- Double: Volume data set (`scripts/hub_test_volume.py`, KOR-35)
  - Capabilities: The data set of the volume gate (§3.1) through the device double: `POST`/`GET /volume/seed` (background seeding, once per hub), `POST /volume/invite` (an admin invitation with a real package), `POST /volume/joined` (notifications, platform role `inviter`), `POST /volume/live` (live load of the live sessions, announced like the outbox).
- Double: Fault switches
  - Capabilities: Orchestrator control routes: cut/restore hub ↔ runner, hub ↔ browser, runner ↔ GitHub double; force guest hooks to HTTP 500; empty the warm pool; stop/start runner; advance fake clocks.
