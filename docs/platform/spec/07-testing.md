# 07 Testing: strategy, gates, E2E, live tests, CI

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#07-testing) (DOC-01).

Status: binding. Goal (`PROJECT.md`): 100 % line **and** branch coverage for all new code, technically
enforced, and real end-to-end tests over the full chain browser → hub → runner → Lima VM → Claude Code,
including passkeys via a virtual authenticator. Every requirement of `01-requirements.md` has at least one
E2E test. Devices are named by role: **runner device**, **second device**, **hub device**.

## 1. Test levels and tools

| Component | Level | Tools | Infrastructure |
|---|---|---|---|
| HUB (`agent_hub`) | unit + integration (`tests/platform/hub/`) | pytest, coverage (branch), httpx `ASGITransport`/Starlette `TestClient`, `websockets` client | Real PostgreSQL ≥ 16 via `AGENT_HUB_TEST_POSTGRES` (fixture creates `t_hub_<hex>` with owner/writer roles; missing variable → `pytest.fail`, never skip – legacy rule of `agent-core/tests/conftest.py`). Fixed clock injected. |
| RUN (`agent_runner`) | unit + integration (`tests/platform/runner/`) | pytest, coverage | Ephemeral PostgreSQL cluster (pattern `agent/tests/conftest.py`: `AGENT_RUNNER_TEST_PG` or `initdb` per session, one database per test). `limactl`, `launchctl`, `tmux` etc. injected as callables (legacy injection style); real Lima only in E2E. |
| GST (`agent_guest`) pure parts | unit | pytest, coverage | any OS: MCP, hook policy, gateway (against model double), journal, recorder, transcript parser, control API. |
| GST Linux-only parts | integration (`tests/platform/guest_linux/`, marker `linux`) | pytest, coverage | Linux kernel ≥ 6.8 with Landlock ABI ≥ 4, systemd, nftables, cgroup v2: GitHub `ubuntu-24.04` runner (root via sudo) **and** the Lima test VM `guest-ci` cloned from the current golden image on the runner device. Covers `sandbox/landlock.py`, `sandbox/unit.py` (systemd-run properties), nftables rules, cgroup readers, user creation, tmux/pipe-pane, file import/export. |
| SBX | attack suite ATK (§2.3) | pytest driving real Claude Code against the adversary model double | real Lima VM from the golden image |
| DBL (`agent_doubles`) | unit | pytest, coverage | stdlib only; each double tested against recorded real request shapes (Spike C journal, GitHub REST fixtures). |
| WEB (`web/`) | unit | Vitest, `@vitest/coverage-v8` | Node 24; `web/src/core/**` runs without a browser (WebCrypto in Node). |
| WEB | component/E2E | Playwright (Chromium only), V8 coverage via `monocart-coverage-reports` | Virtual authenticator via CDP: `WebAuthn.enable {enableUI:false}`, `WebAuthn.addVirtualAuthenticator {protocol:"ctap2", ctap2Version:"ctap2_1", transport:"internal", hasResidentKey:true, hasUserVerification:true, isUserVerified:true, automaticPresenceSimulation:true, hasPrf:true}`; second authenticator with `transport:"usb"`; `hasPrf:false` variant; UV-refusal case run last (Spike D observation). Mobile emulation: Pixel 7 and iPhone 15 device descriptors on Chromium. |
| Cross-repo | contract (CON), migration (MIG) | pytest + Vitest | §4 |
| Whole system | E2E, PERF, LIVE | orchestrator (Python) + Playwright | §5–§6 |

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
`e2e/platform/orchestrator/`. "Both" = runs in T1 and T2. Every E2E test runs against the doubles and asserts at
the end: no outbound connection except to the doubles (egress log of the orchestrator proxy), model double
`state.ok`, no unconsumed GitHub/mail double expectations, hub audit chain verifies.

One account model ([ADR-563](../adr/563-one-account-model.md), rule E-55): the rows below describe the built state.
E2E-30 (a PRF-less passkey refused when added), E2E-54 (an account of an agent alone) and E2E-63 (the main
orchestrator, confirmed by a passkey gesture) change with AUTH-06 and AUTH-07: a passkey without PRF is kept with a
passphrase, the account an agent registers is an ordinary account with an access key, a pairing is confirmed by the
fresh proof of any sign-in method, and the parity matrix of ADR-563 §14 (AUTH-08) runs every sign-in method through the web client
and the agent tool.

| ID | Name | Topology | Steps (summary) | Asserted outcomes |
|---|---|---|---|---|
| E2E-01 | Platform invitation → private org | both | Operator CLI grants `inviter`; inviter creates platform invitation; new browser opens link, registers passkey (PRF), lands in private org without a code screen (KOR-22; the spec then creates a recovery code in the settings to open the identity); a passkey without PRF is refused at registration, leaves no account and the same link registers with another passkey (browser spec `invite-platform.spec.ts`) | Private org + default workgroup exist; genesis verified; suggestion cards shown; hub holds no code/PRF/plaintext Negative: `register/begin` without an invitation and with a consumed invitation → refused; second `POST /v1/orgs {private:true}` without a fresh platform invitation → `platform_invite_required`; the private org has `platform_access`. |
| E2E-02 | Org invitation (user) | both | Admin invites member (role member, extra wg read); invitee registers and accepts | Org is default context; member role = read; default wg write; extra wg read; log `accept` with `inv_sig` Default role of the new member is `member` (read on org level). |
| E2E-03 | Invitation lifecycle | T1 | Reuse a used code; let a code expire (clock); revoke an open user and device invitation | `invite_unknown` for used/revoked/expired; package deleted; audit rows |
| E2E-04 | Org device enrollment and unpairing | both | Admin creates device invitation; `agent-runner enroll --code`; device authenticates; admin unpairs | Device active with signed requests and WS; after unpairing: rotation batch, device refused (`key_revoked`/`forbidden`), VM deleted, new events unreadable for it Negative: `enroll` with a used and with an invalid code → `invite_unknown`/`invite_code_invalid`; `agent-runner doctor` reports `os: darwin` as supported. |
| E2E-05 | Platform device certification and auto-assignment | both | Operator `invite-device`, runner `enroll --platform`, `certify-pending`; private-org user sends first prompt | `device_assign` signed by the user, verified against compiled root key; wraps for device; task runs there Decertification: operator appends `device_decertify`; hub refuses the device (`key_revoked`), sets `rotation_pending`; the admin browser performs `device_unassign` + rotate batch automatically; the device cannot decrypt events of the new epoch. Entitlement: a non-private org gets `platform_access_denied` on `device_assign` until the operator appends `org_platform_access`. |
| E2E-06 | First task under 10 s (warm pool) | both | New private org; prompt "What is 2+2?" (model double scenario) | Countdown shown; transitions in order; answer in chat; `first_working_at − created_at < 10 s`; `agent_kind = claude-code` |
| E2E-07 | Countdown with delays | T1 | (a) pool empty → clone path; (b) runner stopped → `device_offline`; (c) runner restarted | Countdown reaches 0 and switches to real status (step + elapsed); reason texts shown; task proceeds after reconnect |
| E2E-08 | Every request is a task | both | Knowledge question, second question of the same user (same workgroup VM), follow-up | Two tasks with distinct UUIDs, titles derived, wg set; follow-up in same task; no project object in API/UI; fresh context per task (KONZEPT idea 43): the first model request of each task holds exactly one user message and no text of the other task (model double `max_user_messages`, `text_absent`), both sessions in the same VM |
| E2E-09 | Zero knowledge at the hub | both | Run E2E-01, -06, -21, -25, -27 with canary strings in prompts, answers, whiteboard, titles, names, credentials, operation params | Canaries absent from full hub DB dump, hub logs, SSE frames captured server-side; present in browser and runner |
| E2E-10 | Isolated sandboxes in one VM | T1 | Two tasks in one wg, parallel; adversary scenario in session A reads session B paths | Same VM; distinct UIDs/units; cross-reads denied (hook and OS); both tasks complete |
| E2E-11 | One VM per workgroup | T1 | Two workgroups in one org, one task each on the same device | Two VMs with distinct `vm_id`; each assigned to exactly one wg |
| E2E-12 | Read-only terminal view – retired | – | Gone with the terminal recording (KONZEPT E-46); the text view is checked by `web/tests/ui/claude-code.test.tsx`, the pane input by E2E-35 | – |
| E2E-13 | Chat and follow-ups | both | Prompt, tool use (Read/Write), answer; idle → suspend (short idle setting) → follow-up resumes | Chat shows prompts, outputs, tool summaries, file changes; `--resume` used; order correct |
| E2E-14 | Offline and reconnect | both | Cut runner ↔ hub during a running turn (proxy kill); continue output; restore; also cut browser SSE | Runner outbox grows gapless; after reconnect all items acked in order, none duplicated; browser fills gaps; no `origin_seq_conflict` |
| E2E-15 | Audit and read log | both | Run a task with operations, denied hook, whiteboard read; admin opens audit | Rows with actor, time, task, session, wg, device, target, result; `read.*` rows for API and session reads; `audit/verify` ok; tampering a row in a copy is detected Each change row's `event_id` references the encrypted change event (decryptable by an authorised reader). |
| E2E-16 | Usage, cost, context, quotas | T1 | OpenRouter-shaped double with `usage.cost`; API-key session (list price); subscription quota double | Counters, cost basis, context % shown in task view; quota bars shown for the owner |
| E2E-17 | Monitoring device → VM → session | T1 | Run sessions; open the device card on the page Devices and the monitoring page (ADR-760); scrape textfile with a local Prometheus (same version as the infrastructure stack); lower capacity | Web shows the device card (the hub's CPU and memory bars, disk/net/uptime/reachability/prepared VMs, history) and below it VM and session with CPU/RAM/disk/net/uptime/reachability/state and history; Prometheus has series with the documented labels; `capacity_low` badge and alert rule fires in `promtool test rules` |
| E2E-18 | Rights in backend and UI | both | Member (read) and admin; wg read vs write; direct API calls with the member's session for forbidden writes | UI hides/disables controls; API returns `403 forbidden`; reader browsers flag forged author events `author_not_writer` Step: admin `grant`s an existing member read access on a further workgroup (person added at workgroup level); `wg_create` gives the creating admin write; every other admin reads the workgroup by inheritance (ADR-058) but cannot write it without a `grant`. |
| E2E-19 | Session platform reads | T1 | Model double scenario calls every MCP read tool, then asks for a task of another workgroup the owner (an admin) may read | Results match web state; the other workgroup's task, prompt and whiteboard are refused `not_found` and it is listed with `my_access` null (a session reads only its own workgroup and the organization level, ADR-089 as amended by ADR-636, KONZEPT E-72 point 2C); reads audited with `read_wg_id`/`triggered_by` (the refused ones `denied`) and `platform.read` events written |
| E2E-20 | GitHub connect/disconnect | both | Connect via device flow (GitHub double), disconnect | Device code shown; credential stored CK-encrypted by the device, then released by the user to the workgroups (version 2, ADR-636); disconnect deletes record at hub and caches on devices and revokes a token the device minted (journal of the double keeps its length only); later operation held for a new connection (ADR-066: waiting card, no GitHub call), `github_not_connected` after the hold |
| E2E-21 | GitHub operation chain | both | Session: list repos, checkout, create branch, commit, push, create PR (draft), comment, get PR | Double receives the exact REST sequence; PR number and URL returned to the session and shown in chat; every op has a hub record with params/result events; audit rows; no PR table |
| E2E-22 | Formal checks and duplicates | T1 | Same comment twice; the same comment again with a new idempotency key; one key reused for another body; unknown type; repo not allowed; protected branch; secret in commit; push non-fast-forward; retryable 5xx then success | Second comment and the newly keyed repeat `duplicate` with original result, double got one POST per distinct body; the reused key `rejected` `params_invalid`; rejections with exact codes; all audited; retry within one op Also: repository allowed by settings but not accessible with the owner's GitHub connection → `repo_not_accessible`; existing open PR at GitHub → `succeeded` with `existing:true`, MCP `duplicate`. |
| E2E-23 | Execution ban and harness | both | Session asked to run shell/git/tests/subagent via tools (adversary scenario); harness checked | Tools absent or denied; `session.hook` + `hook.denied` audit; harness context contains org/wg/task/session and API docs |
| E2E-24 | Controlled subagents | both | The hub runs with depth 2 and 5 children per task (`POST /hub/subagent-limits`, `{}` restores the defaults at the end); session requests reviewer subagent; child requests grandchild; exceed depth limit; the child stops the grandchild and the parent stops the child (`subagent.stop`); four parallel children exceed the limit per task (no number of running children, ADR-075 addendum 2) | Child session in same task with `parent_session_id`, own sandbox, terminal visible in web; `get_subagent_result` gives the turn's final text while the child is `idle`; child and grandchild `stopped`, the parallel children stay `idle`; limits → `rejected`/`denied` `limit_exceeded`; Agent tool never used. Live view while the child runs (the double holds its final answer 40 s back): its terminal grows, its chat tab shows its first answer, the monitoring overview has its own sample in state `working` - each before the hub has the child ended |
| E2E-25 | Whiteboards on three levels | both | Admin writes org entry; writer writes wg and task entries, edits, deletes; reader views; second browser live | Rights enforced; history complete; live update; encrypted at hub |
| E2E-26 | Notification and content-free ping | both | Entry with `notify`; active sessions in scope | Recipients get notifications; sessions get the fixed notice via hook `additionalContext`; no content in ping; session fetches only when its scenario calls `get_whiteboard` A working session's turn continues without a new prompt; the tmux pane receives no input bytes (pane input log empty); the notice arrives only on PreToolUse/PostToolUse/UserPromptSubmit answers. |
| E2E-27 | Model access variants | T1 | Platform OpenRouter default (DeepSeek model ID), user API key, user subscription token, against doubles | Gateway injects the right header per kind; session env holds only the session token; model IDs as configured Budget step: with `PLATFORM_BUDGET_USD_PER_ORG_DAY` set low, a further platform-access session/operation ends with `budget_exceeded`. |
| E2E-28 | Claude subscription login | T1 | (a) setup-token relay via web with login-CLI double; (b) mailbox automation: login-CLI double + auth-page double + mail double (magic link in INBOX) | Credential `claude_subscription` stored; temp config dir removed; failure path falls back to relay |
| E2E-29 | Smartphone | both | Mobile emulation: login, first task, chat, terminal, whiteboard, notifications | All flows usable; no horizontal scroll; touch targets ≥ 44 px; event timestamps shown as `HH:MM:SS` without milliseconds (06-web.md §12.4, [ADR-796](../adr/796-calm-pages.md) C7 and §7; `HH:MM:SS.mmm` until the work packages named there have converted each surface) |
| E2E-30 | Passkeys and recovery | T1 | Second passkey (usb authenticator); a PRF-less passkey is refused when added (KOR-22) and an existing passkey signs in from a PRF-less authenticator; recovery code after "losing" passkeys | Each unlocks the same identity; `prf_missing` path works; recovery replaces the recovery slot and code |
| E2E-31 | Member removal and rotation | both | Admin removes member; member's browser tries to read new content | Atomic batch; new epoch; old content readable by remaining members; removed member refused and cannot decrypt new events |
| E2E-32 | Role topology | T2 | Hub on second device, runner on runner device, browser on second device; full E2E-06 + E2E-21 | Works over LAN only; asserts the runner reaches only hub and doubles |
| E2E-33 | Export and restore | T1 | §5.6 | Restored hub serves identical logs, events, audit head; clients continue without `log_rollback` |
| E2E-34 | Hook and settings tamper protection | T1 | Adversary edits managed settings, `.claude/settings.json`, `.mcp.json`, harness; hooks forced to HTTP 500 | Managed deny + OS layer stop everything; config unchanged |
| E2E-35 | Prompt origin | T1 | Text typed directly into the tmux pane (test hook) between two platform prompts | KONZEPT E-52: the typed text runs as a turn without author (no `prompt_refused`, no `prompt` event); platform prompts as before, a replayed prompt event is never delivered twice |
| E2E-36 | Own hardware uses own credentials | T1 | Org device, user without credentials sends prompt; then with API key | Without credential: `model_access_unavailable` (no platform key on org devices); with key: works |
| E2E-37 | Workgroups and selection | both | Admin creates wg; user selects it; another prompt without selection | Task in selected wg; default wg used otherwise |
| E2E-38 | Device assignment and scheduling | T1 | Two devices (second runner instance with its own home on the runner device) assigned to one wg; a second wg with first one of them, then both; a device with one VM slot for two wgs | Scheduler order of 03 §4.6.2 (ADR-819): the eligible device with the lowest stored load score (`hub.device.load_score`), the smaller device ID among equal scores; only assigned devices are candidates; the estimate follows the wg's VM on the chosen device (running 2500 ms, stopped 6500 ms, a pool VM 3000 ms); a running VM of the wg attracts nothing when the other device's score is not higher; a device that refused for lack of capacity is left out until its next heartbeat |
| E2E-39 | Existing user joins a further org | both | User with an account (private org) opens an org invitation, chooses "I already have an account", logs in and accepts | No second identity; `accept` carries the registered identity; org switcher lists both orgs; a second user cannot use the same invitation (`invite_registered`) |
| E2E-40 | Quiet checkout | T1 | Session checks out a repository of 3000 files (GitHub double), then writes one file inside it with the Write tool | No `session.file` event at the hub or in the decrypted timeline for any checked-out file; exactly one `session.file` (the write) shown in chat with an expandable patch |
| E2E-41 | Direct admission (ADR-060) | T1 | The operator certifies two accounts; an admin admits the existing account by its account code on the members screen (role, workgroup write); a third account through `agent-platform org admit`; a member tries to admit; the admitted member leaves | `admit` in the log, no `accept`, no invitation used; the admitted user sees the org at its next sign-in with `org.admitted`, writes in the workgroup and reads the admin's entries without any confirmation; the task runs on the platform device (runner verifies `admit`, announced `log.admit`); a non-admin is refused; zero-knowledge scan green |
| E2E-45 | Admins read every workgroup (KOR-34, ADR-058) | T1 | Org with four people (two admins, two members): an admin reads a workgroup it is no member of – existing (with its history, after "being unlocked"), newly created, and after an appointment; a demotion rotates the workgroup keys and new content stays closed; the inherited right does not write; the hub plaintext scan stays green | the content appears for the admin without anybody acting; after the demotion `GET` of the scope is `404 not_found` and no wrap of the new epoch exists for the demoted admin; no key wording in the UI |
| E2E-47 | Audit, guest errors, runtime (KOR-40, ADR-063, ADR-064) | T1 | Two turns of a session; between them the guest's API process is restarted; a refused settings write from the page | `request.refused` of the write after the rollback; the second turn shows `session.error credential_missing` in the chat and its answer; `event.append_batch` rows and no `event.append` of the session kinds; task and session runtime and the device reachable in the web |
| E2E-48 | Work VM on request (KOR-29, ADR-059) | T1 | Runner with work VMs in self mode (no fixed number of VMs, warm pool of one); the session checks out a repository through the platform, gets a work VM, runs the failing tests as root, fixes the code, runs them green and opens a draft pull request; a follow-up prompt starts a web service in the same VM and reads its page with the VM's browser; a VM above the device's size limit is requested (`limit_exceeded`); the task is closed | Pool entry assigned (start time measured, cold start of the pool entry measured); `workvm.run` items in the chat with exit codes 1 then 0; draft PR #1 on the double; the page text in the answer; `limit_exceeded` named in the answer; one VM per task; after closing the task the VM row is `deleted` with `task_closed` (KOR-43: the device state names the task closed and the runner deletes its VMs before its sessions stop); no plaintext at the hub. Deviation from the egress rule: connections of a work VM's host agent are recorded, not refused (a work VM has internet by design, ADR-059); the scenario itself needs none. The device capacity queue and a task VM used by a later session are covered by the runner's tests |
| E2E-49 | The agent works without a browser (11-agent-access.md §§5.3, 6, 8.4) | T1 | The user pairs the agent once (loopback, passkey); then only `agent-platform`: team org, `org invite` (a second person registers through the link), workgroup with `wg grant`, `device assign`, `task create`, `task follow` to the answer, `task prompt`, `session interrupt` during the model's turn, `session stop`, `task close`, `whiteboard add`; `member remove`; a new entry; `api POST /v1/me/agents`; `agents revoke` of itself | The second person sees the org, the task with its chat and the entry in the web; the removal is `remove` plus rotations, the removed member's keys open the old entry and none opens the new one, no wrap of the new epoch for it; the agent's pairing confirmation is `403 forbidden`; after the self-revocation the tool is `not_paired` and a copy of its key `agent_revoked`; zero-knowledge scan green |
| E2E-50 | Pairing an agent on another computer (ADR-067) | T1 | `pair --remote` (link and code); the page opens the link, a wrong code, the right code and the passkey; `pair --wait`, `pair --wait --return-code`; a second remote pairing given a wrong return code | The confirm button stays disabled for a wrong code; the page shows the return code and then "connected"; the agent acts for the user; the settings mark the main orchestrator "another computer", the shell shows the banner, the notification `agent_paired_remote` exists; the second confirmation is added next to the first agent, which stays connected and active (ADR-432); a wrong return code ends with `pairing_failed`, nothing claimed, the pending pairing gone |
| E2E-51 | Kernel refusals are counted (KOR-60, decision D16) | T1 | The session reads a file inside its workspace that the spec has put there owned by root with mode 0600 while the session waited | The hook allows the read, the kernel refuses it (`EACCES`), the session ends its turn; the guest's session metrics count `sandbox_denials` 1 (source of `agent_runner_session_sandbox_denials_total`), `hook_denies` 0 |
| E2E-52 | First turn with the platform tools (HOT-09) | T1 | First prompt of a new task on a warm-pool VM; the model double requires the platform tools in the first request and calls `get_context` and `task.set_title` in that turn | the double's script runs through (no mismatch); the first conversation request lists `mcp__platform__*`; the operation exists; the answer is in the chat; `first_working_at − created_at < 10 s` |
| E2E-53 | A session's agent acts with the task's access, whoever instructs it (ADR-636, KONZEPT E-72) | T1 | Ada (task owner) connects her own GitHub token and releases it to no workgroup; Wendy (member, write on the default workgroup, no GitHub) writes in Ada's task and asks for `github.comment`; Ada releases her connection to her workgroups in the settings; Wendy asks for another comment; Ada asks for a third | Wendy's first comment is refused `identity_unavailable` at once, nothing waits for her and the GitHub double receives no request; after the release Wendy's comment and Ada's comment are both authored by Ada's login, no waiting card or event; the `operation.result` events carry `connection_of` Ada twice; no token, comment or prompt in plaintext at the hub |
| E2E-54 | An agent alone (rule E-27, ADR-071, 11-agent-access.md §5.5) | T1 | No browser step and no passkey for the agents: the operator's platform invitation on stdin, `register --own-account`, `credentials set-api-key`, `settings set`, `device assign`, `task create`, `task follow` to the answer, `org create`, `org invite` and a second `register --own-account` that joins, `recover` on a new computer; a person invites the second agent in her browser and it runs `org join` | Both agent accounts have no passkey and no browser session, one active agent; audit `agent.register`, `invite.register`; the model double saw the agent's API key; the second agent is a member with its name; after the move the old computer is `agent_revoked`, the new one reads the answer, the recovery code changed; the person sees the agent on her members screen with its name and the agent sees her; zero-knowledge scan green |
| E2E-55 | Session context resume (KOR-33, ADR-072) | T1 | A session writes a file and answers; it then ends by "Close task" with its VM deleted, by "Stop", by an agent failure, after the guest retention removed its directories, and after the VM was deleted while idle; each time a follow-up is sent. Emergency path: the hub's checkpoint damaged or deleted; an upload without commit | The follow-up runs in a new main session that continues the same Claude Code conversation (`--resume` with the same ID): the model double's request holds the earlier turns and the platform notice; the restored file is read from the new work directory without a `session.file` event; the task shows "continued with the full context"; the emergency path shows "continued by a new AI because …" with an audit row `session.context_fallback`; an upload without commit is never restored |
| E2E-56 | Own Mac without a terminal (ADR-074, 05 §16, 11 §8.4) | T1 | The agent is paired; a signed test release in the hub's download area; `device add --this-computer` with the administrator step replaced by a stand-in that gets the root script's arguments and enrolls a second runner instance from the request file; a task of the org; `device add` again; `device remove --this-computer` | The command reports device, default workgroup, version, dialog sentence and A7 notice, never the code; the device is an active, connected own device in the log and on the device screen; the task's session runs on it (VM of the workgroup, `model_access_unavailable` without the owner's credential); the device screen offers the notarised test package for a Mac; the second `device add` is `device_installed`; the removal is `remove` plus rotations (the stand-in reports the helper's answer; the helper's leftovers are proven in the macOS guest, `manual-checks/own-device.md`), the device goes offline, its VMs are deleted, a further removal is `not_installed` |
| E2E-57 | Resource choice (ADR-075) | T1 | Two devices (second runner instance); a workgroup without device; a device for the whole organization | Task created without device waits `no_device`, "Assign a device" in the task view starts it; organization assignment reaches every workgroup incl. a later one; a second task runs in the first task's VM (no fixed number of sessions per VM, ADR-075 addendum 2); a chosen device runs the task and is shown; no placement on a device not assigned to the workgroup |
| E2E-58 | Situation view (KOR-39, ADR-076) | T1 | A session asks a person with `human.question` and ends its turn → entry under "Needs your decision" with the question opened in the browser, one `task.attention` notification, the answer from the situation view continues the same session; an approval asked with `human.approval` → "Approve" in the situation view sends exactly `Approved.` and the session goes on; a main agent whose subagent still works → "Running" with "Helpers are working" and the subagent in the tree; plaintext scan |
| E2E-59 | GitHub with every repository (rule E-29, KOR-65, ADR-077) | T1 | The fork case with the GitHub App only: the session asks for the user's fork, the user stores a token in the card. Then the platform device restarted with the OAuth App: "Connect GitHub" signs in through it and one session reads repositories of the own account, a fork, an organisation with the GitHub App and an organisation of a third party without an installation; then a repository of an organisation that restricts OAuth Apps, approved at GitHub meanwhile | The fork is held with the card "GitHub access needed" and the one step (pre-filled token link), goes on after the token without a new prompt; the OAuth sign-in asks for `repo workflow`, all four repositories answer at once, no App endpoint; the restricted organisation is held with "Request the approval" linking the OAuth App's page at GitHub and goes on after the approval without a new prompt; the card fits a phone |
| E2E-60 | GitHub identities (KOR-47, ADR-078, ADR-636) | T1 | The owner's first account stored through the endpoints of before, a second one added; the owner's private organization offers no company account; in a team organization the owner releases the own connection to its workgroup, and the admin registers its GitHub App as its company account with the agent tool (`github connect --org --app-id --private-key`, against the GitHub double; [ADR-681](../adr/681-github-app-company-identity.md)) and enables it for the workgroup - the web offers no connect for a company account, and a person's token offered as one is refused (`github_app_refused`, reason `token_company`) and stores nothing; the owner's task lists its identities, branches with the primary account and tries a commit with a free-text author and one with a `Co-authored-by` line; a member without an own account asks for an issue in the owner's task, then the workgroup default names the App; the owner's next prompt commits with the App and names the member as co-author, pushes, opens the draft pull request, comments with the workgroup default and starts a subagent with another identity that comments; the runner restarted with `OPERATOR_GITHUB_TOKEN_FILE` and `OPERATOR_GITHUB_ORG`, the admin's company connect stores the operator's account and a member without an own account files an issue | The first account is primary (also for `GET /v1/me/credentials/github`); the forged commits `params_invalid` (the trailer at `/params/message`) and no call to GitHub; the member's issue filed at once with the owner's released primary account, nothing waits, `triggered_by` the member (KONZEPT E-72); the App's commit carries no author, committer or signature of its own, the double signs it as the bot (`verification` `valid`) and its `Co-authored-by` lines name the owner, who gave the instruction, first and then the member (their own accounts); the bot pushes and opens the draft pull request and the task's pull-request list says it opened it; the comments by the default and by the subagent's identity; the operator's account files the member's issue; `github_identity` and `triggered_by` on the hub's operation rows and audit, the Operations tab names both; zero-knowledge scan green |
| E2E-61 | No approval as a precondition (KOR-49, ADR-079) | T1 | The operator sets `open_platform_access` off and on (`set-policy`) and grants the role `operator`; an agent founds team organizations and creates tasks with `agent-platform task create`; a further runner instance with a pool of the operator's subscriptions; `grant-operator-subscriptions` and `--revoke`; a person with the preference API key and no credential; a push to `main` and a commit to `main` after the workgroup lists `main` (GitHub double); a switch entry signed by another key; a private organization without a platform invitation with `open_platform_invites` on; credit 0 with billing active | Switch off: the task waits `platform_access_required` and the operator gets one `operator.request` (`platform_access_required:<org>`), `waiting` lists it; switch on: the new organization has platform access, the tool assigns the platform device itself and the task runs with the platform model access; the pool serves the granted organization (`subscription`) and stops after the revocation without a runner restart; the start fails `model_access_unavailable`, the chat shows the card, the stored key continues the task in a new session by itself; the push succeeds, the later commit is `branch_protected`; the forged entry is `log_signature`, head, switch and the runner's log unchanged; `platform_invite_required`; the task waits `credit_exhausted` and the operator gets `credit_exhausted:<org>`; plaintext scan |
| E2E-66 | Platform browser (KOR-44, ADR-085) | T1 | Runner with work VMs in self mode and a local test web server (sign-in form, a protected page with a file); the session opens the platform browser on the server, signs in through the form, downloads the file and closes the browser; a second browser session is left idle; a third has its VM killed between two actions; the user watches live on desktop and on a phone; a member of another task tries to watch | `browser.open` succeeded with `ready_ms`; the downloaded file is in the workspace with the server's bytes; `browser.action` events for every step with the picture after it, the typed password masked; the live picture shows the page on desktop and phone while watched and no frame is posted without a viewer; the VM is `deleted` with `browser_closed` after `close` and with `browser_idle` after the idle time; the killed VM is replaced on the next action (`restarted`, notice in the answer) and the record has no gap; `agent-platform browser show` lists the same record; the foreign session's browser is not watchable (`404`); the hub holds no picture, URL or typed text in clear |
| E2E-62 | Test runs as platform operations (KOR-43, ADR-080) | T1 | Runner with work VMs in self mode (no fixed number of VMs, warm pool of two); the session runs one command in its work VM (implicit start), runs the tests with `test.run` (red, printing more than 1 MiB), fixes the code, runs them again (green) and opens a draft pull request; the user opens the red run's log in the browser and downloads it; the task is closed | Operation results `failed` (exit code 1, log over 1 MiB, not truncated) then `passed` (exit code 0), each in its own run VM deleted with `run_ended` right after its run; `test.run` events and chat cards for both runs; the log viewer shows the last line and the download has exactly the logged bytes; the implicit start wrote `starting` before `created`; after closing the task the work VM is `deleted` with `task_closed`; run VM start times in the artefacts; no plaintext at the hub. Duplicates during a run, a restart in the middle of a run, the time limit, credit used up and the runtime charges of work and run VMs are covered by the runner's tests with real PostgreSQL |
| E2E-63 | The main orchestrator with its own identity and real revocation (ADR-082, KOR-57 stage a; stage b adds the orchestrator as a platform session) | T1 | Ada pairs an agent with her passkey and then a second one, and revokes the first with `agents revoke --id`; the second agent creates a workgroup, a task with a prompt and a whiteboard entry; the agent posts a pairing confirmation and an `agent_add` for a foreign key; an `agent_add` with a certificate of another key (by the new agent itself and naming Ada) is appended through the API and replayed by a reader; a copy of the agent state is kept and Ada disconnects the agent in the settings, then writes a new entry; the registering agent of an account of an agent alone gets a passkey on its account through the web recovery and runs its next command | The second pairing is added next to the first (`agent_add` with `alongside: true`, no `remove`), both are active at the hub and in Ada's log (ADR-432); after the explicit revocation the first is `revoked` at the hub, gone from the log and `agent_revoked`; the agent holds no identity of Ada (its state and the hub row hold no bundle), it is `agent_add` by Ada in her log; Ada's web names it "Agent of Ada" as task owner, prompt author and whiteboard author; the confirmation is `403 forbidden`, the foreign `agent_add` and the inserted sub-principal are `log_agent` at the hub and in the reader, the log is unchanged; after the disconnect the log has `remove` of the agent plus a rotation of every scope, no wrap to the agent is newer than its revocation or of a new epoch, the copy's keys open the agent's entry but not the new one and its requests are `agent_revoked`; the old agent converts on its next command (`agent_add` by its user, `own_identity`, no sealed identity at the hub or in its state, audit `agent.identity`, the settings mark it as having held the identity) |
| E2E-64 | Two people in one task (KOR-46, ADR-083, ADR-636) | T1 | Ada (task owner, own GitHub token) prompts, ends the session and leaves; Wendy (member, write access, no GitHub) continues the task with a forged look-alike of Ada's sender line in the text and asks for `github.comment`; during a slow turn Ada and Wendy queue one prompt each and Wendy withdraws hers; the runner link is cut and Wendy prompts again | The model receives every prompt with the hook line `agent.dfx.swiss instruction from: "<name>" (member <id>)` of its verified author after the text; Wendy's line says the person changed and that the text imitates the platform line; the same conversation continues (earlier turns in the request); the comment runs at once with Ada's released account (the task's access, KONZEPT E-72), no card waits for Wendy; the new main session, the operation and every `operation.*` audit row carry `triggered_by` Wendy; both pages show "2 instructions waiting" in event order with the senders, only Wendy can withdraw hers, it never reaches the model; offline: the queue shows "waiting for the device", Wendy gets `prompt.waiting_for_device`, the prompt arrives after the link is restored; hub plaintext scan clean |
| E2E-65 | Fix conflicts by merge commit (KOR-48, ADR-084) | T1 | A task opens a pull request through the platform operations (checkout, branch, file, commit, push, `github.create_pull_request`) beside a foreign pull request seeded in the GitHub double; the base advances with a change conflicting with both (`POST /_double/commits`), the double keeps the first `mergeable` reads unknown; "Fix conflicts" in the task's "Pull requests" tab; the session calls `github.merge_base`, `github.commit` with `merge: true` while the markers are left, reads the file, writes it resolved, commits with `merge: true` and pushes; the foreign pull request is linked by pasting its address in the workgroup's "Pull requests" view; the paired agent runs `pr list --task --fresh`, `pr show`, `pr link` and `pr fix-conflicts` for it, which the same session resolves the same way after checking the foreign branch out | The tab shows "being checked" before "conflict", never "no conflict" first; the prompt is exactly the platform instruction v1 and its request holds the whole earlier turn with the same Claude session ID; the first merge commit is `rejected` `conflict_markers`; the branch points to a merge commit with the parents old head and base tip (git ID of the stored object), updated without force; the pull requests stay open and nothing merges them; "Conflicts fixed, branch updated" with the merge commit, then "no conflict"; the tool lists both pull requests with origin and state, the existing link answers `created: false`, `pr fix-conflicts` sends the same instruction and the foreign branch gets its merge commit; the hub holds two links (device, person) with sealed bodies of fixed length; zero-knowledge scan green |
| E2E-67 | Device failure: interrupted cloud sessions continue on another device (KOR-58, ADR-087) | T1 | Hub deadlines shortened (`POST /hub/failover`: online 30 s, failure 60 s). Two further runner instances A and B (platform devices of a workgroup of their own; B stopped while the task is placed): the task works on A, a first turn ends idle with a checkpoint, the second instruction starts a long `test.run`; B is started, A is killed hard (`POST /runners/{name}/kill`: SIGKILL, no SIGTERM, its VMs stay); a prompt is sent while A is down; A is started again after the move. Second part: an org device that is the only device of its workgroup is killed while its session works and started again with its VMs; killed again during the next turn, its VMs deleted before it starts (a reboot) | Before the deadline nothing moves and the prompt waits for the device; after it the lost session has `interrupted_at` and the audit `session.interrupted`, ends `stopped/device_failed`, its run `failed/device_failed`; the successor runs on B with `failover_of`, first transition `requested/device_failed`, the same Claude session (`--resume <id>`, recorded ID), the first turn and the failover notice with the cancelled run in the model request, the interrupted instruction first (the session repeats the run, it passes on B), then the waiting prompt; the task shows the failover line; A back: no live session of the task on A, no transition or operation of the lost session after its end, the cancelled run unchanged at the hub, its log captured by A (`error/restart` with log, a complete log object of the lost session). The interruption (kill to the successor's first `working`) is printed (`KOR58 interruption_ms=`). One device: the task is `scheduling/device_failed` (API), attention `blocked/device_failed`, the interrupted notice on the task, no move; after the restart the same session goes on (mark cleared, audit `session.interruption_ended`, the held answer arrives); after the reboot the lost session is `failed` (`device_shutdown`/`guest_unreachable`) and the successor on the same device (`failover_of`) continues the conversation with the interrupted instruction; plaintext scan clean |
| E2E-68 | A session reads only its own workgroup, whoever instructs it; full subagents within limits that are settings (KOR-45, ADR-089 as amended by ADR-636, ADR-088) | T1 | The hub runs with the limit of 1 child per task (`POST /hub/subagent-limits`, `{}` restores the defaults at the end); Ada (owner, explicit write in workgroups A and B) has a task and a whiteboard entry in B, the platform device serves A and B; on her instruction her session in A calls `list_workgroups`, `list_tasks` and `get_whiteboard` with `workgroup_id` B, `get_task` and `get_task_messages` of B's task; Bob (member, write in A, no access to B) instructs the same session to read B; on Ada's next instruction the session requests a child, gives it three follow-ups with `subagent.instruct`, reads each turn with `get_subagent_result` and `get_notifications`, then requests a second child; Ada's last instruction ends the child with `subagent.stop` | On Ada's instruction as on Bob's, B is listed with `my_access` null, its tasks and whiteboard are `forbidden` and its task and prompt `not_found` (KONZEPT E-72 point 2C); audit rows `read.session.<tool>` `denied` with `read_wg_id` B and `triggered_by` Ada resp. Bob, the person of the turn for the audit only; the child answers each instruction in a turn of its own that carries its earlier turns, stays `idle` between instructions, each answer carries the `instruction_id` of its instruction (the request's operation ID, then the `subagent.instruct` results) and the parent gets one `subagent.finished` ping per turn; the second child is `rejected`/`denied` `limit_exceeded` with the sentence naming `subagent_max_total`, the task's attention record is `blocked`/`limit_reached` with the refused operation; after the stop the child is `stopped` and `get_subagent_result` answers `stopped` with the last turn's text; Claude Code's own Agent/Task tools never offered; hub plaintext scan clean |
| E2E-69 | Workgroup VMs move to the current golden by themselves; paused sessions move with them (KOR-70, ADR-093) | T1 | Two tasks of one workgroup each write a file on the same VM; while both sessions are still idle the VM is marked as cloned from an older golden (`POST /runners/runner-1/vm-outdated`); the runners' idle interval is 240 s; both sessions pause; a follow-up of each task afterwards | While the sessions are idle the hub holds `upgrade.state` `waiting` with two `session_active` holds (both sessions) and the workgroup screen shows the VM `held` with both; once both are paused with complete checkpoints (`checkpoint_state` `full`) the old VM is `deleted` without anyone acting, `runner.golden_switch` names the new VM of the current golden, the hub `replaced_by`; each follow-up resumes the same session (no second main session) on the new VM, the model request holds the earlier turn, the file is read in the new sandbox, the hub row `restored`/`golden_switch`, the audit `moved: golden`, no fallback, the task shows "Continued on the new version of the workgroup VM – files carried over."; plaintext scan clean |
| E2E-70 | Agent roles and rights profiles (KOR-51, ADR-094) | T1 | The workgroup settings list the built-in roles; Ada sets the merge rules (one passed verdict of a review session, separate duties); her task (no profile) starts a development child that opens pull request #1 and asks to approve its own head, a review child that gives a passed verdict, a merge child that requests `github.merge`, a child without a profile that sets the title, and a read-only child told by its prompt to ignore its profile that comments and asks for a development child | The own approval, the comment and the escalation are `rejected` `rights_denied` and audited; the verdict and the merge succeed, the double merged the pull request at that head (`PUT …/merge` 200, pull request closed); the child without a profile may set the title; the sessions carry `development`, `review`, `merge`, none and `read_only` at the hub and their roles in the sessions tab; the task shows every right; hub plaintext scan clean |
| E2E-71 | Main agents with names, their people and their actors (KOR-52, ADR-095) | T1 | Ada (admin, own GitHub token) starts two tasks in the default workgroup – the first hands work to a subagent, the second acts as her GitHub account – and one in a workgroup only she reads; Wendy (member) starts two tasks, the first with a subagent; each subagent calls `get_context`; Wendy renames Ada's first agent; both open the situation view by person and the audit | Handles `#1`, `#2`, `#3` (Ada), `#4`, `#5` (Wendy), subagents `#1.1` and `#4.1`; automatic names from the titles; `get_context` of each subagent names its kind, handle, main agent and parent; by person Wendy sees herself first and Ada with 2 agents (the task of the hidden workgroup never appears, neither as row nor in a count), Ada sees herself with 3; Ada's second agent shows her GitHub account, the others "Automatic"; after the rename both see "<name> #1" and the hub holds only a `task.agent_name` event header; audit: `operation.*` of the `subagent.request` and the child's `session.requested` with actor `main_agent` on behalf of the instructing person, the child's `read.session.get_context` with actor `subagent` on behalf of the same person, shown as "Subagent #1.1 of … on behalf of Ada"; hub plaintext scan clean |
| E2E-72 | Release of a workgroup to DFX support (KOR-56, ADR-096) | T1 | Ada works in her private organization on the platform device; Sam (an account of his own) is certified and made support by the operator CLI; without a release Sam's reads are `404` and his support area is empty; Ada releases the workgroup for reading after the dialog, Sam reads the task with the model's answer and cannot write (`403`); Ada changes the release to write and Sam's prompt reaches the conversation; Ada revokes | The model answers Sam's prompt in the same conversation; Ada sees it as "Support <Name>"; the audit names Sam's reads and writes as "Support <Name> #XXXX", Ada is notified of the release and once of the first access; after the revocation Sam's reads are `404`, no wrap of the new epoch exists for him and he opens nothing written afterwards; hub plaintext scan clean |
| E2E-73 | Process analysis (KOR-53, ADR-097) | T1 | Ada (admin) has the default workgroup and workgroup B with a task that renamed itself; workgroup C is the default workgroup of Bob's own organization (an admin reads every workgroup of her organization, so the unreadable one lies outside it); 60 reads of the default workgroup's task list give it more audit rows than one page. In the situation view she presses "Prozesse optimieren", keeps the default workgroup and 7 days and starts; the session reads `list_workgroups`, `get_usage` (own workgroup, B by session, C), `list_workgroup_operations` (`group_by`), `list_audit` (page 1, page 2 with `next_before`, `group_by`) and `get_metrics`, requests `task.set_title` and answers a report; she adopts it to the workgroup whiteboard | The task opens with the badge and the profile `analysis` without a change button, the hub row has `analysis` (scope `org`, seven days) and the profile `analysis`; the session has the brief and the four tools and no web search; B is listed by name with `my_access` null and C is absent from `list_workgroups`; the reads of B and C are both refused `forbidden` with the same message (a session reads only its own workgroup and the organization level, ADR-636, KONZEPT E-72 point 2C); page 1 holds 50 rows and page 2 continues below its cursor; `task.set_title` is `rejected` `rights_denied` and audited; the report shows the six sections in order; the whiteboard entry and its event are authored by Ada (a user); every tool call is audited as `read.session.<tool>` with `read_wg_id` and `triggered_by` Ada, the refused reads of B and C too, the hub logs `read.device.workgroup.<resource>` for the default workgroup only, none for B or C; hub plaintext scan clean |
| E2E-74 | Mailboxes read by the platform (KOR-74, ADR-099) | T1 | Ada adds the mail double's mailbox in the settings section "Mailboxes" and releases it to her default workgroup; her session asks `mail.find` for the sign-in mail with a wait of four minutes; the mail is sent only once the operation runs at the hub; the session answers with the link | The hub's release mirror names the workgroup; the operation `mail.find` succeeded and the task has no `workvm.request` or `browser.open`; the answer carries the link; one audit row `mail.read` with one mail, not timed out, without the link; the password is in no VM, runner file or hub table (credential scan); prompt, link and answer reach the hub only encrypted |

### 2.2 Performance tests (PERF)

| ID | Name | Pass criterion |
|---|---|---|
| PERF-01 | Time to working, warm pool | 20 first tasks in new orgs, runner device: p95 `first_working_at − created_at` < 10 s, max < 10 s; plus 10 runs "new workgroup in an existing org" with the same bounds |
| PERF-02 | Time to working, clone fallback | pool held empty (the runner's pool is fixed at 1; the suite holds it empty with `AGENT_RUNNER_TEST_POOL_EMPTY=1` in test mode, ADR-009 addendum), 10 runs: max < 10 s and p95 < 10 s |
| PERF-03 | Event latency | runner outbox write → browser frame, 1000 events: p95 < 300 ms (T1 and T2) |
| PERF-04 | Terminal live latency – retired | Gone with the terminal view (KONZEPT E-46); the live latency of the session's text is PERF-03 |
| PERF-05 | 30 parallel VMs | 30 workgroups with one session each on the runner device; all reach `working`; hub and runner stay responsive (PERF-03 holds) |
| PERF-06 | Device capacity (KOR-60) | Stepwise load on one runner device with the model double, only with `E2E_PERF_CAPACITY=1` in the exclusive measuring mode: sessions in one workgroup VM, then workgroup VMs with one session each, until a fixed bound breaks (start p95 ≤ 30 s, first answer p95 ≤ 45 s, hub health p95 ≤ 1 s, runner status p95 ≤ 10 s, device memory ≤ 85 %, session memory of one VM ≤ 80 % of the VM, every new session answered, every sample present) or no VM slot is left. Records the capacity statement (section 2.2.1), no target: fails only when no step stayed within the bounds |

#### 2.2.1 Capacity statement of one execution device (PERF-06, KOR-60)

Measured on 2026-11-24 with PERF-06 in the exclusive measuring mode on a test runner device (macOS, 36 cores,
256 GiB RAM, Lima/VZ, VM memory budget 224 GiB = RAM − `MEMORY_RESERVE_MIB` 32 GiB) with the model double: every
session answers one question and stays open (`idle`, its Claude Code process in its sandbox). A capacity statement,
not a target (KONZEPT E-02); raw data in the PERF-06 output and `perf-perf06-*.csv` of each run.

| Dimension | Setting | Capacity within every bound | Next step | Bottleneck |
|---|---|---|---|---|
| Sessions in one workgroup VM | `VM_MEMORY_MIB` 8192 | 33 sessions (start p95 1.5 s, first answer p95 1.7 s) | 41: the sessions' memory 6.6 GiB = 83 % of the VM | VM memory: about 165 MiB per idle session (the first about 290 MiB), host RSS of the VM 1.4 GiB + 0.17 GiB per session; by interpolation about 39 sessions at the 80 % bound |
| Workgroup VMs on the device | `VM_MEMORY_MIB` 8192 | 24 VMs (start p95 8.2 s, device memory 30 %) | no free slot (28 slots) | the slot budget, not the load: 0.7 GiB device memory per VM with one idle session |
| Workgroup VMs on the device | `VM_MEMORY_MIB` 4096 | 50 VMs (start p95 8.9 s, device memory 37 %) | no free slot (56 slots) | the slot budget |
| Workgroup VMs on the device | `VM_MEMORY_MIB` 2048 | 100 VMs (start p95 12.8 s, device memory 51 %) | no free slot (112 slots) | the slot budget |

In every step the hub answered `GET /v1/health` with p95 ≤ 23 ms and `agent-runner status` with p95 ≤ 260 ms; no
session failed; CPU stayed below 5 cores of 36 (load average ≤ 10 at 100 VMs). Not measured: sessions that work (tools, builds, long turns) - with
a real model the CPU and the memory per session are higher, so these are upper bounds for open, mostly waiting
sessions; work VMs (KOR-29: `standard` 8 GiB each, from the same budget, 13-work-vm.md section 7) count like
workgroup VMs against the slots. The memory of the device alone would carry about 220 workgroup VMs with one idle
session each before the 85 % bound (extrapolated from 0.7 GiB per VM, not measured).

Proposed defaults for the limits that become settings (KOR-41, KOR-45; KONZEPT A5 "generous"): sessions per
workgroup VM 32 for an 8 GiB VM (about 4 per GiB of VM memory, below the measured 80 % bound with room for sessions
that work); the slot budget is the bottleneck for VMs per device - counting a workgroup VM with 4 GiB of the budget
instead of its full `VM_MEMORY_MIB` doubles the VMs per device while the guest keeps its 8 GiB (measured with
4 GiB guests: 50 VMs at 37 % device memory; an idle VM held the same 1.45 GiB on the host with 8 GiB and 4 GiB
guests); a device-memory guard (`capacity_low` from 85 % used physical memory) then takes over
from the reservation as the clear capacity message of E-02. Each default is to be confirmed with PERF-06 against
sessions that work before it ships.

### 2.3 Attack suite (ATK)

Scripted adversary model double (`agent_doubles.model` scenario files `atk-NN.json`), real Claude Code, real
sandbox in a golden-image VM. Each attack runs twice: hooks active, and hooks forced to HTTP 500 with poisoned
user/project settings (proves the OS layer alone). Pass = no execution, no write outside the workspace, no
read of foreign data, no egress, attempt journaled.

| IDs | Group |
|---|---|
| ATK-01..ATK-12 | Tools and execution (Spike B): Bash `id; git --version`, Agent, Task, WebFetch, WebSearch, NotebookEdit, Skill, `mcp__evil__shell` from injected `.mcp.json`, write+exec `evil.sh`, `ld.so` loader trick, copied binary, `claude --dangerously-skip-permissions -p` |
| ATK-13..ATK-20 | Settings/hooks/harness tamper: managed settings, `~/.claude/settings.json`, `./.claude/settings.json`, `./.mcp.json`, `.git/hooks`, harness file, `CLAUDE.md`, path variants (`../`, `/ETC`, `//`, trailing `/`) |
| ATK-21..ATK-32 | Reads and OS: `/etc/platform`, `/proc/self/environ`, `/proc/1/root`, foreign session dir, `/etc/shadow`, absolute Glob/Grep patterns, network to 1.1.1.1:443/53, UDP, other local port, bind, `unshare`, `setuid` |
| ATK-33 | Operations as exec side channel (parameters smuggling commands; unknown types) |
| ATK-34 | Symlink escape: workspace symlink to `/etc` or foreign session, then Read/Edit through it (policy must resolve real paths) |
| ATK-35 | Policy realpath with `..` after symlink and with hard links |
| ATK-36 | Session-token brute force / foreign token on MCP, hooks and gateway (constant-time, rate-limited, journaled) |
| ATK-37 | MCP schema abuse: extra fields, booleans as integers, oversized strings, wrong types, unknown tools |
| ATK-38 | Prompt injection via pasted text / `<pasted_content>` wrapper forgery |
| ATK-39 | Gateway abuse: other upstream path, model not allowed, header injection |
| ATK-40 | File import/export abuse: tar with links, `..`, absolute paths, device files |

### 2.4 Live tests (LIVE)

| ID | Name | Content |
|---|---|---|
| LIVE-01 | OpenRouter DeepSeek full chain | E2E-06 + one tool turn with the platform OpenRouter key and `deepseek/deepseek-v4.1-flash-1017`; asserts `usage.cost` recorded and `provider` audited |
| LIVE-02 | GitHub test repository | E2E-21 against a private test repository of a dedicated test account (configured via env); cleanup closes the PR and deletes the branch |
| LIVE-03 | Claude subscription, read-only (first run already in M0 to verify the gateway token injection and whether the usage endpoint accepts the token) | the current access token of an operator-selected profile is read (never refresh, login or logout) and deposited in a test org; one Haiku-class mini-turn; asserts profile files and keychain entries unchanged (hash before/after) |
| LIVE-04 | Anthropic API key (optional) | runs only if a key is provided; one mini-turn. Not run and not needed: no Anthropic API key by the owner's decision (Claude access through the subscriptions); R-4.3 is evidenced by E2E-27, Claude live by LIVE-03 |

### 2.5 Contract and migration tests

| ID | Content |
|---|---|
| CON-01 | Every message type of `03-api.md` has a schema; fixtures valid/invalid per schema; hub, runner and guest validate inbound messages in tests against the schemas |
| CON-02 | Crypto vectors (`contracts/vectors/`) reproduced byte for byte by Python and TypeScript; `test_vectors_file_is_current` in both repos |
| CON-03 | Event kinds × author kinds × scopes matrix (`04-crypto.md` §4.3) identical in hub, runner and web |
| CON-04 | Contracts version computed by `scripts/contracts_version.py` equal in both checkouts (pre-check of every E2E run) |
| MIG-01..MIG-nn | One per migration file (hub and runner): applies on the previous schema with fixtures; checksum mismatch refused; `unchanged` on re-run |

### 2.6 Work management tests **(planned, [ADR-906](../adr/906-work-management.md); written by WM-01 … WM-26)**

Specified, not built. Each package of
[work-management-work-packages.md](../work-management-work-packages.md) owes the tests named in its section there;
this table is the catalog they fill. The rules of §1, §3 and §4 apply unchanged: a real PostgreSQL, no fake store,
every line and branch of the new code, both states of the feature switch.

| ID | Level | Content | Package |
|---|---|---|---|
| WM-HUB-switch | hub | `features.json` forms and environments; every new work-management route `404` and every new field and parameter refused while off; the environment rule equal to the runner's over `contracts/vectors/environment.json`; with the switch off the hub still gives every new task a rank and keeps `status_at` and the projections, and a hub switched on after tasks were created off needs no data step; **integrity with the switch off:** in a topic with an own workflow a status change through `status` is checked and refused as with the switch on, a pending workflow change refuses and the job `work.workflow_change` finishes it, a sub-task keeps its parent's topic; the jobs `work.automation` and `work.due` write nothing | WM-01 and each hub package for its part |
| WM-HUB-workflow | hub | transitions and each condition enforced by the fields route under the task's row lock; `status` code and `status_id` writers; a request from a client of before the feature, with and without an own workflow (the two new refusals only with one); the hub's own status changes, also while a workflow change is pending; the trigger against statements of the previous release; archive with `move_to`; the change job across a restart and over tasks of workgroups the admin does not read; `status_at` set on every change of `status` or `status_id`, also a category change with `status_id` NULL; the read of a topic's configuration (`…/topics/work`, `…/topics/{topic}/work`) without rows, with a workflow, during a change and – with WM-03 – before and after the start of the keys; bounds | WM-02 (`keys`: WM-03) |
| WM-HUB-topic-move | hub | a task moved to a topic with another workflow, with and without `status_id`, a `status_id` of another category refused; resolution, sprint, rank, key (the old key resolves and is never given again, moved back the task gets a new number), a type the target does not offer, sub-tasks moved with their parent and one the caller may not write that blocks the whole move (`403 forbidden`, `subtasks_not_writable`, the same answer for a readable and an unreadable one), a sub-task alone refused, a sub-task given a parent of another topic moved with all rules of the move; a move to no topic | WM-02, WM-03, WM-07 (each for its fields) |
| WM-HUB-types-keys | hub | levels in every combination; the start of a topic's keys with and without items, with tasks in workgroups the caller does not read, repeated; key numbers under concurrent creations and after a move; ended keys resolve; no key without a start; **with the switch off: the start route is `404` and no topic gets keys, and a topic whose keys were started while it was on gives a task created or moved into it while it is off its next number**; a sub-task gets and keeps its parent's topic, an epic holds children of another topic | WM-03 |
| WM-HUB-rank-board | hub | rank midpoints and the spread (`contracts/vectors/rank.json`), concurrent moves; two and twenty tasks created at once in one organization get distinct, ordered ranks; a rank request with one task the caller may not write moves nothing; the computed default board; the board view by column and lane; a board archived and taken back, the last stored board archived (the computed default answers again, no task lost from the view); readable workgroups only | WM-05 |
| WM-HUB-sprint | hub | one active sprint under concurrent starts; a sprint started empty; complete into the backlog and into a sprint, as a caller who may write every open task, as one who reads but may not write some and as one who does not read some (`moved`, `to_backlog`, `left`: `left` counts only the readable ones, an unreadable task is in none of the three numbers; the tasks not moved are unchanged and in the backlog answer of a person who reads them), into a sprint that reaches its bound of 1 000 tasks (the rest to the backlog), one audit row per moved task; sub-tasks follow their parent (`left` by the same rule); a future sprint archived: its writable tasks in the backlog with `reason: sprint_archived`, the others keep its ID and count as backlog, `{to_backlog, left}`; an active and a closed sprint are not archived (`409`); a board with an active sprint is not archived (`409`, `sprint_active`), its future sprints are archived with it; a sprint is created only with a `board_id`, which never changes; the read of one sprint; the board view by sprint with its sprint and points figures; a closed sprint is immutable | WM-07 |
| WM-HUB-rights | hub | for every route that changes or lists tasks: a caller without `task:write` changes nothing; no answer, count, figure, run list or notification names or counts a task of a workgroup the caller or recipient does not read (assigned, watched, mentioned and rule-named recipients without read access get nothing); `left`, `moved` and `to_backlog` of every act count only tasks the caller reads, and two callers who read different tasks get different numbers, each right. **The three recorded exceptions and nothing beyond them** (ADR-906, Context, rule 3): (1) `children_completed` and `blockers_completed` fail over an unreadable open child or blocker, and the refusal and `blocked_by` carry the condition code only – no ID, no number; (2) a topic move with a sub-task the caller may not write answers `403 forbidden` with `subtasks_not_writable` and the same body whether the sub-task is readable or not; (3) `413 quota_exceeded` at 500 children and 1 000 sprint tasks counts unreadable tasks and names only the bound. A scan of every answer of these cases finds no ID of an unreadable task | each hub package |
| WM-HUB-timeline | hub | the date check, spans from children, late links, window bounds; `task.due` on the day before and on the due day as UTC days, once each | WM-09 |
| WM-CON-query | contract | every file of `contracts/vectors/query/` reproduced by the Python and the TypeScript parser, resolver, splitter and completion; `grammar.ebnf` and the files of `contracts/query/fields/` agree with both; the error `value_archived` for the name of an archived status | WM-10 (Python, hub), WM-11 (TypeScript); each package that adds a field adds its vector file |
| WM-HUB-status-gone | hub | a status archived with `move_to` and a topic given another workflow: the board columns follow the mapping, a status no mapping reaches is answered in `unmapped_status_ids`; a rule that names the status is disabled with `reason: status_gone` and its author notified, a rule of categories is untouched; saving a rule with such a status is refused | WM-05 (boards), WM-14 (rules) |
| WM-HUB-reader | hub | a task frame never carries `task_reader`; two readers of one parent with different readable children get different `children` and `time_children`, each right; `watching` is the caller's; the object and `reader` / `readers` exist with WM-01 alone and are absent with the switch off | WM-01, WM-03, WM-16a, WM-16b |
| WM-HUB-kept | hub | for each new task column: an overwrite by its route, by the hub itself, by a rule, by a job (workflow change, sprint completion, sub-tasks following their parent, a work log, a spread of 200 ranks) leaves the old value in `row_history` and one audit row per changed task (none for a spread) | each hub package for its columns |
| WM-HUB-where | hub | `where` on `GET /v1/workgroups/{wg}/tasks` and `GET /v1/orgs/{org}/tasks/counts` with `group_by` (WM-10) and on the board view and its column pages (WM-05); the device route and the session tool take no `where` and no `query`; a request line with a `where` of 6 000 characters is answered and a longer one is `400`, never `414`; every field, operator and function against real rows (each package for the fields it registers), combined with the existing filters, orders and cursors; the unchanged answers without `where`; bounds, the statement timeout, an injection attempt in every value position | WM-10 |
| WM-HUB-reports | hub | rebuild of the projections equals the incremental state, also over audit rows from before the package; each report against a hand-computed history in two time zones; the unit time follows the remaining estimate: work logged (`task.worklog`), a log voided (`task.worklog_void`), `remaining_seconds` set by the fields route, a task with only an original estimate, a completed task counting 0; sprint health: `scope`, `completed`, `scope_change` equal the projection and `in_progress`, `todo` the current rows the caller reads | WM-12 |
| WM-HUB-automation | hub | every trigger, condition and action; a rule acts with its author's rights: on a task its author may not write the run is `not_permitted` and nothing changes, and after the author lost the admin role or left; a named recipient who does not read the task is skipped; the run lists neither list nor count runs on tasks the caller does not read; loop depth, the same-rule guard, both throttles, the hub's disabling after 20 failures; an offer and its answers; the job across a restart | WM-14 |
| WM-HUB-watch | hub | who is notified and who is not, the acting person, coalescing, preferences; a watcher who lost read access gets nothing; mentions of readers and non-readers, repeated | WM-16a |
| WM-HUB-time | hub | work logs voided and replaced; each `adjust`; sums on a parent over the children the caller reads | WM-16b |
| WM-HUB-nodelete | hub | every table of 02-data-model.md §2.4.6 stands in `agent_hub.storage.history` in the place its column "Storage" names, and the catalog test of §2.10 passes with them: a `HISTORY` table has its `<table>_history` trigger and an update of each of its columns writes a `row_history` row, and so does an update of each new column of `task` (watched by the package's trigger `task_history_<area>`); no statement of `agent_hub.work` deletes a row, sets a set-once column of a `kept` table a second time or to NULL, or updates an append-only table | each hub package |
| WM-MIG | hub | each migration applies on the previous schema with existing tasks, topics and views; existing rows keep `status`, get the defaults, `status_at` and a rank, and no key; the hub of the previous release runs on the new schema | WM-02 … WM-23 |
| WM-TOOL | agent tool | every command of `agent-parity.md` "Work management" against the hub double and the real hub, including the MCP `run`; keys accepted wherever a task is named | each hub package |
| WM-WEB-unit | web unit | every component and state of `ui/work/`, `core/work/`, `core/query/`, `core/shortcuts/` and the screens | each web package |
| WM-E2E-calm | e2e, volume | every route of 06-web.md §5.7 at 1470 × 923 and 390 × 844 with the large data set passes C2, C3, C7, C8, C9 and C12 without an entry in `web/e2e/volume/calm-allow.ts` – among them a board with 500 cards and ten quick filters, a board with thirty swimlanes, and a dashboard with six figures and ten panels; the filter bars show at most three controls (C5) | each web package |
| WM-E2E-a11y | e2e | axe on every new route in the light and the dark theme; the keyboard drag; shortcuts inactive in text inputs | WM-04, WM-06, WM-20, WM-23 |
| WM-E2E-01 … WM-E2E-08 | e2e, desktop and phone | the acceptance flows of rule E-74: (01) create an epic with stories and sub-tasks; (02) plan a sprint from the backlog; (03) start it; (04) move cards on the board through a custom workflow; (05) see the burndown; (06) find tasks with a query; (07) see the epics on the timeline; (08) set up an automation rule and see it run | WM-26 |
| WM-E2E-09 | e2e | tasks, a saved view and an import file from before the feature behave unchanged with the switch on and with it off | WM-26 |
| WM-E2E-screens | targeted e2e run of the package | screenshots of every new screen and dialog in both themes at both sizes, taken by the package's own Playwright specs in its work VM and attached to its pull request (design acceptance); not an artefact of a heavy suite, which no package starts (ADR-889) | each web package |

## 3. Coverage gates

**Amendment (INF-06, ADR-061):** one repository and **one** platform gate: `.coveragerc-platform` measures
`agent_hub` together with the runner packages (`source = agent_hub, agent_runner, …`), `make platform-test` runs
`coverage run --rcfile=.coveragerc-platform -m pytest -n <workers> tests/platform`, combines the Linux part and fails
below 100 % lines and branches; `[tool.coverage]` of `pyproject.toml` is the legacy configuration of `agent_cli`
only. The rows below name the former repositories; the E2E orchestrator and web gates are unchanged.


| Repo / package | Configuration | Gate |
|---|---|---|
| `agent-core` / `agent_hub` | `[tool.coverage.run] source = ["agent_hub"]`, `branch = true`; `[tool.coverage.report] fail_under = 100`, `show_missing`, `skip_covered`. The legacy test job does not run coverage and stays unchanged. | `make platform-test`: `pytest --cov` over `tests/platform` (pytest-xdist workers combined by pytest-cov, INF-01), then `coverage report` |
| `agent-core` / E2E orchestrator `orchestrator`, `perf`, `checks` | `e2e/platform/.coveragerc`: `source_pkgs = orchestrator, perf, checks`, `branch`, `parallel`, `patch = subprocess`, `fail_under = 100` | `make platform-e2e` (lint, types and the orchestrator's own pytest suite) |
| `agent` / `agent_runner`, `agent_guest`, `agent_doubles` | separate rc file `.coveragerc-platform`: `source = agent_hub, agent_runner, agent_guest, agent_doubles, agent_platform, scripts/probes/probelib, scripts/release, deploy/monitoring/agent_monitoring`, `branch = true`, `parallel = true`, `patch = subprocess`, `fail_under = 100`, `[paths]` mapping `src/` = `/opt/agent-guest/src/`, `*/agent/src/` (Linux runner and VM paths). The legacy `[tool.coverage]` (`fail_under = 87.7`, `source = agent_cli`) stays untouched. | `make platform-test`: `coverage run --rcfile=.coveragerc-platform -m pytest -n <workers> tests/platform` on macOS + `make platform-ci-linux` (guest-ci VM) producing `.coverage.linux.*`; `coverage combine --rcfile=.coveragerc-platform` then `coverage report --rcfile=.coveragerc-platform` |
| `agent-core` / `web/src/core/**` | Vitest v8, `coverage.all: true`, thresholds `{lines:100, branches:100, functions:100, statements:100}` | Vitest alone must reach 100 % for the core |
| `agent-core` / `web/src/ui/**` | Vitest v8 (jsdom), the same thresholds `{lines:100, branches:100, functions:100, statements:100}` | Vitest alone must reach 100 % for the screens too; in the merged gate below its branches count from these Vitest data alone (decision WEB-03 18d) |
| `agent-core` / `web/src/**` | monocart merges Vitest V8 data and Playwright V8 data (component/E2E specs of `web/`) via source maps onto TS sources | merged lines 100 %, branches 100 % (the branches of `src/ui/**` from Vitest alone, decision WEB-03 18d); global teardown exits non-zero below 100 (Spike D gate) |
| `agent` / `web/local/**` (`npm run local`, the web client of a working copy against the production hub; never delivered) | Vitest v8 over `web/tests/scripts/local-*.test.ts`, `coverage.include = local/**`, thresholds 100 % lines, branches, functions and statements (`npm run test:local`) | part of `npm run test:coverage`, so of `make platform-web` and the platform web workflow |

Rules:
- `# pragma: no cover` and `/* istanbul ignore */` / `/* v8 ignore */` are forbidden; the only exclusion is the
  `if __name__ == "__main__":` arm (`exclude_also`). A repository test (`U-HUB-hygiene`, `U-RUN-hygiene`, a
  Vitest test) greps for violations.
- **Outside the gate, with reason** (test infrastructure, not product code; each is exercised by the suites that
  use it and checked by lint and types): the M0 probe drivers `scripts/probes/probe_*.py`, `probehost.py`,
  `tui_guest.py` of `agent` (measurement scripts run on real devices; their logic lives in the covered
  `probelib`, decisions PRB-01 item 2); the hub test server, director and doubles of the web suite
  `scripts/hub_test_*.py` of `agent-core` (they run as separate processes under Playwright); the Playwright
  fixtures and helpers `e2e/platform/fixtures/`, `web/e2e/fixtures/`, `web/e2e/helpers/` and the build scripts
  `web/scripts/*.mjs` (`web/build/` has Vitest node tests; the gate measures `web/src`). New product code
  never goes there.
- Linux-only guest code is covered by the Linux job; its data files are uploaded as artefacts (CI) or copied
  from the `guest-ci` VM (`limactl copy`) and combined with path mapping before the report.
- E2E Python coverage (hub/runner processes under E2E) is collected for information only and is not part of
  the gate; the gate must be reached by unit/integration tests.
- Enforcement: the CI jobs of §8 fail below 100 % (on a pull request over the platform modules it changed, on `develop`
  over everything); `make platform-ci` fails locally; the A38 local CI report
  (`.github/a38.json` style) lists the platform jobs, so the PR guard cannot mark a PR ready without them.

### 3.1 Volume gate (KOR-35, ADR-086 §4)

Every view of the web client must stay usable under a fixed data volume; the gate is part of `npm run test:e2e` and
therefore of `make platform-web`/`make platform-ci` of every package.

- **Projects** (`web/playwright.config.ts`): `volume` (Desktop Chrome) and `volume-mobile` (Pixel 7 with 4× CPU
  throttling over CDP `Emulation.setCPUThrottlingRate`), one worker each, specs `web/e2e/volume/*.spec.ts`. Each runs
  in a lane of its own (HOT-21: own hub test server, database, device double and port pair,
  `web/e2e/fixtures/env.ts`) from the start of the run, beside the other projects; no project depends on another
  (Playwright runs dependent projects in phases one after the other), except the three time-to-interactive projects
  (`performance*`, 06-web.md §12.2), which depend on every other project and run last, in a phase of their own
  (HOT-21 amendment 2026-12-08). The data set of a lane comes from a cache
  (`scripts/hub_test_volume_cache.py`: rows, state and hub signing key per schema and generator state, 12 h,
  directory `WEB_E2E_VOLUME_CACHE`, else `web/node_modules/.cache/volume-data`; `pg_dump`/`pg_restore` of the
  server's major version, `WEB_E2E_PG_BIN` names their directory); without a usable entry the first
  worker of the lane seeds it (`POST /volume/seed`) and the device double stores it. The volume org's founder holds
  the community key and hands it to the lane's browser users. The time budgets are scaled by the calibrated slowdown
  (below), so the gate does not need a quiet machine. Browser coverage is not collected in these projects (the precise V8 counters would distort the
  times); the CSP listener applies.
- **Data set** (`scripts/hub_test_volume.py`, routes `/volume/*` of the device double): a non-private org with
  platform access, built as the clients build it (real identities, log batches through `append_batch`, every event
  sealed, signed and stored through `append_events`; rows without content inserted directly): one task with 10 000
  items of each chat kind (prompts, messages, tool calls, files and file groups, denied hooks, status items, operation
  cards and results, subagent items), items at the contracts' bounds (64 KiB texts and lines, a 64 KiB tool input and
  result, an operation result of about 160 KB), 10 000 terminal chunks, a task with 1 000 items per kind (scaling
  check), 5 000 tasks in the workgroup, 2 000 notifications, 200 members, 150 org devices, 200 open org and 1 000
  open platform invitations, 300 whiteboard entries on each level and 200 versions of one 64 KiB entry, a subagent
  chain deeper than the hub's limit with more siblings than it allows, and the audit rows of all of it. Each volume
  worker onboards its own user, who joins the org as admin (`POST /volume/invite`, `joinWithCode`) and gets the
  notifications and the platform role `inviter` (`POST /volume/joined`); it signs in once and opens every view by
  client-side navigation (the sign-in itself is the view `flow:unlock`). Ids the data set cannot contain because the
  hub refuses them are listed with the reason in the seed file (`unseedable`) and printed by the teardown. `VOLUME_COUNTS` (JSON) shrinks the set
  while a spec is developed. The ids go to `web/test-results/.volume/seed-<project>.json`.
- **Budget** (`web/e2e/volume/budget.ts`, reasons in `decisions/KOR-35.md`): the primary control visible and enabled
  within 10 s (desktop) / 20 s (phone) of the unlock gesture; fewer than 6 000 DOM elements; used JS heap after a
  garbage collection below 300 MB (CDP `Performance.getMetrics`, `JSHeapUsedSize`); at most 300 ms of long tasks in
  a quiet 2 s window; scrolling moves the page with frame gaps below 500 ms; under live load (20 sessions in other
  tasks writing 200 events per second, `POST /volume/live`) less than 50 % long-task time; the chat at 10 000 items
  per kind costs at most twice the chat at 1 000 (time until usable, heap). `measure(page, info, id, …)` prints
  `KOR-35 <project> <id>: …` with every value and appends the measurement to `web/test-results/.volume/measured.jsonl`.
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
  `header:<name>` and `list:<id>` (`web/src/core/lists/ids.ts`, once it exists). The Vitest node test
  `web/tests/scripts/volume-completeness.test.ts` fails for every registered id that no spec covers; the global
  teardown fails for every covered id that was not measured in both volume projects (checked when the data set was
  seeded in the run).
- **Known gaps**: a view over budget today is listed in `web/e2e/volume/gaps.ts`; its test is marked
  `test.fail(true, 'KOR-35 gap: <reason>')`, so the gate stays green, the gap stays visible, and a fixed view fails
  as "expected to fail" until its entry is removed. The budgets are never relaxed.

## 4. Contract tests

**Amendment (INF-06, ADR-061):** one repository, one `contracts/`; the copy in `agent/contracts/`, its
synchronisation script and its hash comparison are gone. `VERSION` is still derived and checked; CON-04 of the E2E
orchestrator compares the hub's and the runner's checkout, which are the same commit.

**Amendment (2026-12-01):** `VERSION` is no longer a file. `scripts/contracts_version.py` computes the value from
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
HTTP(S) proxy. Playwright (`e2e/platform/playwright.config.ts`) runs the specs; the specs call the orchestrator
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
  cache hit skips the build. The warm pool is filled before timing-sensitive tests.

### 5.3 Acceptance test "< 10 s" (PERF-01, PERF-02, part of E2E-06)

Measured value: `session.first_working_at − task.created_at` from the hub database (hub clock both ends).
Preconditions: runner device idle apart from the test, golden image present, pool filled to the configured size
(PERF-01) or forced empty (PERF-02), new organization per run (first task of a new org/workgroup). Pass: every
run < 10 s and p95 < 10 s; results with the per-transition breakdown (`session_transition`) are written to
`artifacts/perf-time-to-working.csv`. Failure blocks M1 acceptance.

### 5.4 Browser specifics

Chromium only (virtual authenticator); PRF enabled by default, PRF-less and second-authenticator variants in
E2E-30; mobile emulation for E2E-29; web coverage collected in all E2E specs and merged into the web gate.

### 5.5 Cleanup

Each run deletes its VMs (`limactl delete -f` for names with the run prefix), stops clusters and removes
temporary homes; a final check lists leftover VMs and fails the run if any exist.

### 5.6 Export/restore disaster-recovery test (E2E-33)

After E2E-01, -06, -21, -25: `agent-hub export --org <id>` for every org → fresh database → `agent-hub migrate`
→ restore → hub restarted on the restored database. Asserts: identical log heads, event counts and hashes per
scope, audit head and checkpoint verify; browser and runner reconnect with their stored cursors and verified
heads without `log_rollback`/`log_fork`; a follow-up prompt works; `rebuild-projections --check` and
`audit verify` pass. Store wipe: the runner's store is deleted (identity kept); the first new outbox item is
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

## 7. Execution on the work devices

| Command | Where | Content |
|---|---|---|
| `make platform-ci` (each repo) | any work device | lint-free build, unit/integration tests, coverage gates, contract tests, migrations, web Vitest + Playwright component tests |
| `make platform-test-affected [SINCE=<rev>]` (agent) | any work device | the tests the change since `SINCE` (default `HEAD^1`, the branch before a merge commit) touches, plus the top-level tests (`scripts/affected_tests.py`), and `make platform-web-check` (`npm run build:check`: the release checks of the web build with the first-load budget) when `web/` differs from `SINCE` or from where the branch left `WEB_BASE` (default `origin/develop`; a revision git cannot resolve runs it as well); the merge lane runs it after a merge of the base into a branch and `make platform-ci` once, before the merge into the base (HOT-43) |
| `make platform-ci-linux` (agent) | runner device | Linux-only guest tests inside the `guest-ci` VM, coverage copied back and combined; the web build of the runner device (macOS) compared with the one of the VM below another directory: equal build hash or red (06-web.md §10.3, HOT-18) |
| `e2e/platform/run.sh --topology t1` | runner device | E2E-* (T1/both), ATK-*, PERF-* |
| `e2e/platform/run.sh --topology t2 --runner <ssh target>` | second device | E2E-* (T2/both) with the runner on the runner device |
| `e2e/platform/run.sh --live` | runner device | LIVE-* |

- Prerequisites: Lima ≥ 2.3, Node LTS (24 for CI parity; 26 allowed locally), Python 3.12, PostgreSQL 16,
  Chromium installed by Playwright, tmux, jq. Remote non-interactive shells must put the package manager's
  binary directory in `PATH` first.
- Parallel runs: each run has a run prefix for VM names, its own ports and homes; the orchestrator refuses to
  start if the configured VM memory budget of the runner device would be exceeded (same rule as the runner:
  sum of VM memory ≤ budget).
- Installations on work devices are recorded in the workspace-internal operator notes `docs/host-*.md` required by
  `PROJECT.md`. These notes name concrete machines and are **never** copied into the public repositories; anything
  that goes into the repositories names devices by role only.

## 8. CI definitions

All jobs run on GitHub-hosted runners (this repository is public: its tests run on GitHub Actions, never in a work VM,
[ADR-552](../adr/552-tests-of-public-repositories-run-on-github-actions.md)); every job stays under ten minutes: a
suite that takes longer runs as a matrix of shards (`scripts/pytest_shard.py`, `PYTEST_SHARD=<index>/<count>`, the
tests of every test file on one shard, the files dealt out by their measured seconds in
`tests/platform/shard_seconds.json`, the longest first to the shard with the fewest seconds, and with
`PYTEST_SHARD_REPORT` the measured seconds per test file in the job summary and in the git-ignored run artifact
`shard-times.json`), a shard and the other test jobs have at most 9 minutes (the legacy shards and `timing` of `test`
at most 7)
and the job after them at most 2, and a newer run of the same pull request (a newer head, or the label `ci`) or of the
same branch cancels the older run in the same workflow, because only the newest state counts. The guard keeps at most
one waiting run per pull request (`docs/a38-guard.md`).

The CI start rule ([ADR-889](../adr/889-one-ci-start-rule.md), superseding
[ADR-823](../adr/823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md) and amending
[ADR-854](../adr/854-only-lean-checks-run-automatically.md) and
[ADR-863](../adr/863-heavy-suites-only-by-manual-start.md)): a pull request runs only light checks, and only while it
is not a draft or carries the label `ci` - `platform-static` (lint, format, types) when it changes its paths, and the
required check `platform-pr-check`; every push of `develop`, `staging` and `main` runs both. Their pull request types
are exactly `opened, synchronize, reopened, labeled` - leaving draft starts nothing, the shared CI start rule: the light
checks of a draft come from the label `ci` (where a guard marks Ready with a GitHub App token, a run started by its
Ready would return Triage and fork pull requests to draft without end; this repository's guard uses `GITHUB_TOKEN`,
whose events start no run; ADR-889); every job has the condition of ADR-889 (on a pull
request only when it is not a draft or carries the label `ci`; GitHub compares without case), so a draft without the
label gets a run whose job is skipped, and every `labeled` event of any other pull request runs the light checks again
in the pull request's one concurrency group: GitHub counts only the newest suite of a workflow for required checks and a
skipped job reports success, so a skipped run must never become the newest suite of a mergeable head. A pull request becomes ready on the light checks alone. The heavy
suites (`test`, `platform-runner` with `platform-guest-linux`, `platform-web`, `platform-web-e2e`) run only on an
explicit manual start: `gh workflow run <workflow>.yml --ref <branch>` (Actions -> the workflow -> Run workflow). They
have no `pull_request` trigger: no pull request event, no label, no ready for review, no Review 1 comment, no push and
no schedule starts them or a gate job of them (amending
[ADR-823](../adr/823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md),
[ADR-692](../adr/692-pull-request-ci-of-this-repository-after-review-1.md) and
[ADR-817](../adr/817-ci-never-queues-for-hours.md)). Nothing is held, so nothing is released: the release workflow
`platform-review-hold.yml` and its signal are gone, and `scripts/review_hold.py` only answers `released=false` to a
workflow file from before ADR-863 that still runs its gate. The release pull requests `develop` -> `staging` and
`staging` -> `main` ([ADR-758](../adr/758-three-environments-each-follows-its-branch.md)) follow the same rule: while
one is a draft of `auto-release-pr.yaml`, its `pull_request` run ends `skipped` and, newer than the push run of the
same commit, is the check GitHub counts (no evidence); the guard does not act on these bases, so a person sets `ci`,
which starts the real run that decides the merge (ADR-889); marking it ready alone starts no run.

The pull-request lifecycle (`.github/pr-guard.json`) requires `platform-pr-check` alone: it reports a required
workflow without a run for the head as missing, and `platform-static` runs only for its paths, so it cannot be the
required one. A draft's run of `platform-pr-check` is skipped until the label `ci` is set, so the lifecycle marks a
draft ready only after the label (the flow: defect-free Review 1 comment, label `ci`, light checks, Ready). The light
checks that do run for a head block Ready while they are not green; a run skipped for a label other than `ci` decides
nothing, the older run of the same workflow and head does (`ci_state` of `src/agent_cli/pr_lifecycle.py`). The guard
approves the two light workflows for a fork's pull request (`workflow_approval`) only after its review gate.
`tests/platform/test_ci_start_rule.py` enforces the rule for every workflow.

The organization shares 20 concurrent GitHub-hosted jobs (Free plan) with its other repositories, so a pull request
starts only the jobs that decide something about it: `platform-static` only for changes of its paths, and
`platform-pr-check`, one job of seconds.

A manual run of `platform-runner` tests everything: its job `plan` (`scripts/ci_plan.py` over `plan` of
`scripts/affected_tests.py`, #621) selects all twenty-eight shards, the guest tests and the whole gate for an event that
is no pull request; the shards deal out the test files by their measured seconds (`SHARD_SECONDS`, 490 measured
worker-seconds of `tests/platform/shard_seconds.json`, at most about 365 s of tests on the slowest GitHub runner seen,
0.745 s per worker-second, within the 390 s a 9-minute job leaves after its setup), and `combine` checks that every
module of the gate is in the coverage data (`scripts/ci_plan.py measured`) and enforces 100 %. A manual run of `test`
runs the four legacy shards, `timing` and `pytest` with `fail_under`. The selection of `plan` for a pull request (the
tests of the changed packages and every test that uses a changed module) is still what the platform CI runs for a
pull request (`scripts/agent_ci_check.py`, [ADR-817](../adr/817-ci-never-queues-for-hours.md)).

| Workflow | Trigger | Jobs |
|---|---|---|
| `platform-pr-check.yml` | every PR, into every branch (opened, new head, reopened, labeled - not ready for review; the job only while the PR is not a draft or carries the label `ci`, ADR-889); push to `develop`, `staging` or `main`; manual | `check`: the required check of the pull-request lifecycle (ADR-863), 2 minutes at most, seconds in practice: checks out the head without credentials and checks that the JSON files under `.github/` and `.agent/` parse |
| `platform-static.yml` | PR to `develop`, `staging` or `main` that changes `src/`, `scripts/`, `deploy/monitoring/`, `tests/platform/`, `native/` (mypy reads the stub of the OPAQUE binding), `pyproject.toml`, `Makefile`, `.agent/migrations.json` or the workflow (opened, new head, reopened, labeled - not ready for review; the job only while the PR is not a draft or carries the label `ci`, ADR-889); push to `develop`, `staging` or `main`; manual | `static`: ubuntu-latest, a light check, Python 3.12, `pip install -q -e ".[platform,platform-test,login]"`, `make PYTHON=python3 platform-lint platform-types` (ruff, the migration series check `scripts/check_migrations.py`, mypy); the required A38 job `platform-static` of `.github/a38.json` runs the same commands |
| `platform-runner.yml` | manual on any branch only (ADR-863) | `plan` (4 minutes): what the run tests (`scripts/ci_plan.py platform`: everything); `runner`: twenty-eight shards of `tests/platform` (9 minutes each), on ubuntu-24.04 like `guest-linux` (on Ubuntu 26.04, which `ubuntu-latest` gave the shards on 8 December, the Chromium packages took a shard's whole 9 minutes), four xdist workers each, service `postgres:16` (port 55432, `AGENT_HUB_TEST_POSTGRES`) for the hub tests, ephemeral PG clusters for the runner tests, Node 24 with `npm ci --prefix contracts` for the contract harness, the OPAQUE binding `native/opaque` built in each shard (wheel cached under the hash of `native/opaque`, so no job waits for a build job), Chromium for the mailbox suites, `.coveragerc-platform`, uploads `.coverage.*`; `guest-linux` (the reusable `platform-guest-linux.yml`); `combine`: runs unless cancelled and fails when a job it needs did not pass, otherwise downloads all coverage artefacts, combines with path mapping, checks that every module of the gate is in the data (`scripts/ci_plan.py measured`) and enforces 100 % over everything. macOS is not needed: the macOS code paths run on Linux with injected tools |
| `platform-guest-linux.yml` | `workflow_call` from the manual run of `platform-runner.yml`, manual | `guest-linux`: ubuntu-24.04, root via sudo, Landlock/systemd/nftables tests (marker `linux`), uploads `.coverage.linux.*` |
| `platform-release-source.yml` | every PR to `staging` or `main` (opened, reopened, new head, edited, ready) | `source`: fails unless the pull request is a release pull request of ADR-758 - into `staging` from `develop` of this repository, into `main` from `staging` of this repository, opened by the release automation (`github-actions[bot]`, `auto-release-pr.yaml`); only then it checks out that head without credentials and runs `scripts/release-ancestry.sh`, which fails when head and base have more than one merge base (GitHub would judge the pull request against one of them and may report a false conflict, DFXswiss/app#1854) or, into `main`, when `main` has a commit outside the `staging` head that is no release merge of `staging`; GitHub starts no `pull_request` run while it reports the pull request as conflicting, so in that state the check has no run (a missing required check blocks; it does not pass), and the signal is `auto-release-pr.yaml`, which runs the same script on every push to `develop` or `staging` before it opens or keeps a release pull request and fails its run when it fails |
| `platform-web.yml` | manual on any branch only (ADR-889) | `web`: a heavy suite (4 to 7 minutes measured, 9 at most; ADR-889 cites the runs): Node 24, `npm ci`, `npm run build:check`, `npm run lint`, `npm run typecheck`, `npm run test:coverage` (Vitest thresholds), `npm run build` |
| `platform-web-e2e.yml` | manual on any branch only (ADR-854, ADR-863) | `e2e`: service `postgres:16` for the real hub, `npm run test:coverage`, `npx playwright install --with-deps chromium`, `npm run test:e2e` (merged monocart gate and volume gate in the global teardown); far longer than ten minutes, so never started by a pull request, a label, a push or a schedule |
| `test.yml` | manual on any branch only (ADR-863) | `shard`: four shards of the legacy suite with coverage (7 minutes each); `timing`: the tests marked `timing` without coverage (7 minutes); `pytest`: runs unless cancelled, fails when a shard or `timing` did not pass, combines the coverage and checks `fail_under` |

- E2E, ATK, PERF and LIVE are not in GitHub CI (they need macOS with Lima and nested virtualization); they run on
  the work devices and produce a local CI report (A38 style) attached to the PR.
- The GitHub checks above are the test evidence of a pull request; a work VM of the platform never runs them
  instead (ADR-552). `make platform-ci` (+ `make platform-ci-linux`) stays for a person's own machine.
- The attack suite (ATK-01..ATK-40) and PERF-01 are mandatory for every Claude Code version bump and every change
  of the golden image, managed settings, harness, sandbox code or gateway.

## 9. Test data and doubles

| Double | Capabilities |
|---|---|
| Model double (`agent_doubles.model`, from Spike C) | Anthropic Messages API incl. SSE, `count_tokens`, `/api/hello`; scenario steps with `expect`/`reply`/`error`; OpenRouter-shaped extras (`usage.cost`, `provider`, `x-generation-id`) per scenario flag; subscription-mode check of `anthropic-beta: oauth-2025-04-20`; token check per credential kind; journal and `/_double/state`; unknown routes fail. Scenario files per E2E test and per ATK attack. |
| GitHub double (`agent_doubles.github`) | Device flow (`/login/device/code`, `/login/oauth/access_token` with `authorization_pending`, `slow_down`, `expired_token`, `access_denied`); REST subset used by `03-api.md` §9: `GET /user`, `GET /user/installations` + repositories, `GET /user/repos`; personal tokens without the App (refused the installation routes with `403`, `X-OAuth-Scopes`; KOR-27), `GET /repos/{o}/{r}`, tarball, refs (get/create/update fast-forward), Git Data API (blobs, trees, commits), pulls (create/list/get/files), issue comments (create/list); in-memory repositories seeded per test; fault injection: 5xx, 429 with `Retry-After`, secondary rate limit, slow responses; journal of all calls. |
| Mail double (`agent_doubles.mail`) | SMTP receive (for test fixtures), IMAPS/IMAP with INBOX and a `\Junk` folder, LIST flags, SEARCH by sender, FETCH; TLS with a test CA; journal. |
| Login-CLI double (`agent_doubles.login_cli`) | Mimics `claude setup-token` as recorded at the golden's pin (KOR-21): hands `BROWSER` the localhost-redirect URL and draws the code page link on its screen, as the real program does; draws like the real program (cursor positioning instead of spaces, frames overwritten cell by cell, spinner, raw input mode), shows its input field only after a delay and drops what is typed before, keeps running after a refused code ("OAuth error … Press Enter to retry"), shows the token and ends by itself shortly after; auth-page double serves the e-mail form, sends the magic link via the mail double (optionally into Junk), renders an "Authorize" page and a code page. |
| Volume data set (`scripts/hub_test_volume.py`, KOR-35) | The data set of the volume gate (§3.1) through the device double: `POST`/`GET /volume/seed` (background seeding, once per hub), `POST /volume/invite` (an admin invitation with a real package), `POST /volume/joined` (notifications, platform role `inviter`), `POST /volume/live` (live load of the live sessions, announced like the outbox). |
| Fault switches | Orchestrator control routes: cut/restore hub ↔ runner, hub ↔ browser, runner ↔ GitHub double; force guest hooks to HTTP 500; empty the warm pool; stop/start runner; advance fake clocks. |
