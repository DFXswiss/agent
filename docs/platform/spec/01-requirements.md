# 01 Requirements and traceability

> As built: the register [`spec-deviations.md`](../spec-deviations.md) has no entries for this document (DOC-01).

Status: binding.
The concept and the client's binding rules are [`KONZEPT.md`](../KONZEPT.md) (German; first
source for everyone working on agent.dfx.swiss).
Every requirement of its concept (Grundprinzip, §1–§14 and idea 26;
built after the short version of 21 November 2026) is listed sentence by sentence;
bullets that contain several requirements are split.
"Vorschläge" and optional points are decided here and
justified in the cited ADR.
Block R-P lists the binding guardrails of the assignment (`PROJECT.md`).

Columns: **ID** | **Ref** (link to the anchor in `KONZEPT.md`, numbered as in its full version: § and bullet/sentence,
`b3` = third bullet, `s2` = second sentence; the short version's §13–§15 are idea 26, §13.N and §14 there) |
**Requirement** | **Decision / interpretation** | **Comp** (HUB, WEB, RUN, GST, SBX, DBL, MON, E2E) |
**Spec** | **Tests** (IDs from `07-testing.md` §2; unit/integration suites as `U-<COMP>-<area>`).

Rules: every row names at least one `E2E-*` test (R-14/R-15/R-P rows name the test that proves the decision).
A requirement is done only when all listed tests pass in the hermetic suite (and, where listed, the live suite).

## R-0 Grundprinzip

- ID: R-0.1
  - Ref: [GP s1](../KONZEPT.md#k-gp)
  - Requirement: Invitation-based, encrypted platform for AI-supported tasks.
  - Decision / interpretation: Realised by R-1 (invitation) and R-5 (E2E encryption).
  - Comp: HUB, WEB, RUN
  - Spec: 00 §1, 04
  - Tests: E2E-01, E2E-09
- ID: R-0.2
  - Ref: [GP s2](../KONZEPT.md#k-gp)
  - Requirement: Hierarchy consists exclusively of Organization → Workgroup → Task.
  - Decision / interpretation: No other container object exists in schema, API or UI.
  - Comp: HUB, WEB
  - Spec: 02 §2.2, §2.4
  - Tests: E2E-08, U-HUB-schema
- ID: R-0.3
  - Ref: [GP s3](../KONZEPT.md#k-gp)
  - Requirement: `agent-core` coordinates and synchronises.
  - Decision / interpretation: Hub is coordinator (scheduler, operation registry, fan-out) – ADR-002.
  - Comp: HUB
  - Spec: 00 §2, 03 §4.6.2, §6
  - Tests: E2E-06, E2E-38, E2E-57
- ID: R-0.4
  - Ref: [GP s3](../KONZEPT.md#k-gp)
  - Requirement: AI sessions run on assigned execution devices.
  - Decision / interpretation: Only devices assigned to the workgroup are candidates.
  - Comp: HUB, RUN
  - Spec: 03 §4.6.2
  - Tests: E2E-06, E2E-38
- ID: R-0.5
  - Ref: [GP s4](../KONZEPT.md#k-gp)
  - Requirement: Entry without configuration.
  - Decision / interpretation: Invite link → passkey → first task; private org, default workgroup and platform device are created/assigned automatically.
  - Comp: WEB, HUB
  - Spec: 04 §5.3, 03 §4.6.1, 06 §3–§4
  - Tests: E2E-01, E2E-05

## R-1 Invitation and identity

- ID: R-1.1
  - Ref: [§1 b1](../KONZEPT.md#k-1-b1)
  - Requirement: New users are added only by invitation.
  - Decision / interpretation: No self-registration endpoint; `register/begin` requires a valid `invite_id` (or an authenticated add-passkey).
  - Comp: HUB, WEB
  - Spec: 03 §4.1, 04 §5.1
  - Tests: E2E-01 (incl. `register/begin` without invitation refused), E2E-02, U-HUB-passkeys
- ID: R-1.2
  - Ref: [§1 b1](../KONZEPT.md#k-1-b1)
  - Requirement: New customers are added only by invitation.
  - Decision / interpretation: "Customers" = external users invited by a platform invitation created by a user with platform role `inviter`; they get a private org.
    ADR-004.
  - Comp: HUB, WEB
  - Spec: 03 §4.2, 04 §4.8, §5.3
  - Tests: E2E-01
- ID: R-1.3
  - Ref: [§1 b1](../KONZEPT.md#k-1-b1)
  - Requirement: New devices are added only by invitation.
  - Decision / interpretation: Org device invitations (`invite kind=device`) and platform device invitations (operator CLI).
  - Comp: HUB, RUN
  - Spec: 04 §5.8, §5.9
  - Tests: E2E-04 (incl. enroll with used/invalid code → `invite_unknown`), E2E-05
- ID: R-1.4
  - Ref: [§1 b2](../KONZEPT.md#k-1-b2)
  - Requirement: Invitations are generated as codes and passed on.
  - Decision / interpretation: 128-bit code, text form `XXXXX-…`, link `/invite#<code>`; hub sees only `invite_id`.
  - Comp: WEB, HUB
  - Spec: 04 §3, §5.7
  - Tests: E2E-02, E2E-03
- ID: R-1.5
  - Ref: [§1 b3](../KONZEPT.md#k-1-b3)
  - Requirement: Users accept the invitation.
  - Decision / interpretation: `accept` log entry signed by invitee and `sk_inv`.
  - Comp: WEB, HUB
  - Spec: 04 §5.2
  - Tests: E2E-02
- ID: R-1.6
  - Ref: [§1 b3](../KONZEPT.md#k-1-b3)
  - Requirement: Users set up a passkey.
  - Decision / interpretation: WebAuthn with UV required and PRF: a passkey without PRF output is refused at registration, when added and in a recovery (KOR-22); a recovery code is created on request in the settings.
    ADR-006, ADR-055.
    Superseded by [ADR-563](../adr/563-one-account-model.md) §1, §6 ([E-55](../KONZEPT.md#e-55); built by AUTH-04 … AUTH-06): users set up a sign-in method of their choice; a passkey without PRF is kept with a passphrase.
  - Comp: WEB, HUB
  - Spec: 04 §5.1, 03 §4.1
  - Tests: E2E-01, E2E-30
- ID: R-1.7
  - Ref: [§1 b3](../KONZEPT.md#k-1-b3)
  - Requirement: Users sign in at `agent.dfx.swiss`.
  - Decision / interpretation: Passkey login certifies a session key (12 h) and unlocks the identity in one gesture; RP ID = host of `AGENT_HUB_PUBLIC_URL` (localhost in tests).
  - Comp: WEB, HUB
  - Spec: 04 §5.4, §4.9
  - Tests: E2E-01, E2E-30
- ID: R-1.8
  - Ref: [§1 b4](../KONZEPT.md#k-1-b4)
  - Requirement: Devices are paired with an invitation code.
  - Decision / interpretation: `agent-runner enroll --code`.
  - Comp: RUN, HUB
  - Spec: 04 §5.8, 03 §6.1
  - Tests: E2E-04
- ID: R-1.9
  - Ref: [§1 b4](../KONZEPT.md#k-1-b4)
  - Requirement: Devices then authenticate cryptographically with a device-specific key, like SSH, without requiring SSH.
  - Decision / interpretation: Ed25519 device key, `agent-request-v1` signed requests and signed WebSocket upgrade.
  - Comp: RUN, HUB
  - Spec: 03 §1, §6
  - Tests: E2E-04, U-HUB-auth
- ID: R-1.10
  - Ref: [§1 b5](../KONZEPT.md#k-1-b5) (proposal)
  - Requirement: One-time codes.
  - Decision / interpretation: **Adopted**: every code is single use (L7, hub marks used).
    ADR-005.
  - Comp: HUB, WEB, RUN
  - Spec: 04 §4.7, §5.7
  - Tests: E2E-03
- ID: R-1.11
  - Ref: [§1 b5](../KONZEPT.md#k-1-b5) (proposal)
  - Requirement: Expiry times.
  - Decision / interpretation: **Adopted**: users 72 h, devices 24 h default, max 30 d. ADR-005.
  - Comp: HUB, WEB
  - Spec: 03 §12
  - Tests: E2E-03
- ID: R-1.12
  - Ref: [§1 b5](../KONZEPT.md#k-1-b5) (proposal)
  - Requirement: Revocation / unpairing.
  - Decision / interpretation: **Adopted**: `invite_revoke`; an org invitation also ends with the admin right of the user that created it (its `remove` or demotion, 04 §4.7); device unpairing via `remove`/`device_unassign` with atomic rotation; platform `device_decertify` (hub refuses the device, `rotation_pending`, admin browser performs `device_unassign` + rotate batch).
    ADR-005.
  - Comp: HUB, WEB, RUN
  - Spec: 04 §5.10
  - Tests: E2E-03, E2E-04, E2E-05 (decertification steps)
- ID: R-1.13
  - Ref: [§1 b3](../KONZEPT.md#k-1-b3), [§2 b2](../KONZEPT.md#k-2-b2), [§8 b1](../KONZEPT.md#k-8-b1)
  - Requirement: An existing user can accept an invitation to a further organization without a new identity.
  - Decision / interpretation: Decided: invitation screen offers "I already have an account"; `accept` with the registered identity (04 §5.2a); since ADR-060 an admin may also admit an existing account directly (`admit`, 04 §5.13).
  - Comp: WEB, HUB
  - Spec: 04 §5.2a, §5.13, 06 §3.1
  - Tests: E2E-39, E2E-41
- ID: R-1.14
  - Ref: [E-27](../KONZEPT.md#e-27), [E-04](../KONZEPT.md#e-04)
  - Requirement: An AI agent uses the platform completely without a person: it creates an account through an invitation itself, signs in with its own key and can do everything a person can; it takes the account to another computer and adds or recovers its orchestrators without a person.
  - Decision / interpretation: `register --own-account` → `POST /v1/agent-accounts` with named signature proof (`agent-signature-v1`) instead of WebAuthn; a recovery code at registration; `recover` (`recovery/finish` with `agent`); `agents confirm` (`POST /v1/me/agents` by the agent of an account without a passkey); the table "Without a person" of `agent-parity.md`.
    The person's passkey approval stays for accounts of persons (idea 34).
    [ADR-071](../adr/071-agent-own-account.md).
    Superseded by [ADR-563](../adr/563-one-account-model.md) §10 ([E-55](../KONZEPT.md#e-55); built by AUTH-04, AUTH-07): an ordinary account with an access key (`register --key`, `POST /v1/keys/register`), no mandatory recovery code, and a new main orchestrator confirmed by a fresh proof of a sign-in method of the account for every account alike.
  - Comp: HUB, WEB, E2E
  - Spec: 11 §5.5
  - Tests: E2E-54, `tests/platform/tool/realhub/test_alone.py`, `test_without_person.py`

## R-2 Onboarding and first task

- ID: R-2.1
  - Ref: [§2 b1](../KONZEPT.md#k-2-b1)
  - Requirement: Right after passkey login a first task is proposed (e.g. research or GitHub PR).
  - Decision / interpretation: Start screen offers suggestion cards ("Research", "GitHub pull request", free prompt); selecting one prefills the composer.
  - Comp: WEB
  - Spec: 06 §4
  - Tests: E2E-01, E2E-06
- ID: R-2.2
  - Ref: [§2 b2](../KONZEPT.md#k-2-b2)
  - Requirement: An organization named in the invitation becomes the default context.
  - Comp: WEB, HUB
  - Spec: 04 §5.2, 06 §4
  - Tests: E2E-02
- ID: R-2.3
  - Ref: [§2 b3](../KONZEPT.md#k-2-b3)
  - Requirement: Otherwise a private organization is created automatically.
  - Decision / interpretation: Browser appends `genesis{private:true}`.
  - Comp: WEB, HUB
  - Spec: 04 §5.3
  - Tests: E2E-01
- ID: R-2.4
  - Ref: [§2 b4](../KONZEPT.md#k-2-b4)
  - Requirement: Every organization has workgroups.
  - Decision / interpretation: Genesis always creates the default workgroup; admins create more (`wg_create`).
  - Comp: HUB, WEB
  - Spec: 04 §4.7
  - Tests: E2E-37
- ID: R-2.5
  - Ref: [§2 b4](../KONZEPT.md#k-2-b4)
  - Requirement: Without explicit selection the default workgroup is used.
  - Decision / interpretation: Composer preselects the default workgroup; selectable otherwise.
  - Comp: WEB
  - Spec: 06 §4
  - Tests: E2E-37, E2E-06
- ID: R-2.6
  - Ref: [§2 b5](../KONZEPT.md#k-2-b5)
  - Requirement: Every user request, even a simple knowledge question, automatically creates a task.
  - Decision / interpretation: There is no prompt path without a task: `POST /v1/tasks` for new requests, follow-ups belong to their task.
  - Comp: WEB, HUB
  - Spec: 03 §4.6
  - Tests: E2E-08
- ID: R-2.7
  - Ref: [§2 b5](../KONZEPT.md#k-2-b5)
  - Requirement: The task has a unique ID.
  - Decision / interpretation: UUIDv7, client-generated, unique at the hub.
  - Comp: WEB, HUB
  - Spec: 02 §2.4
  - Tests: E2E-08
- ID: R-2.8
  - Ref: [§2 b5](../KONZEPT.md#k-2-b5)
  - Requirement: The task has a short description.
  - Decision / interpretation: Deterministic title from the prompt (encrypted `task.meta`); the session may refine it via `task.set_title`.
  - Comp: WEB, RUN
  - Spec: 06 §4.2, 03 §9
  - Tests: E2E-08
- ID: R-2.9
  - Ref: [§2 b5](../KONZEPT.md#k-2-b5)
  - Requirement: The task is assigned to a workgroup.
  - Decision / interpretation: `task.wg_id` mandatory.
  - Comp: HUB
  - Spec: 02 §2.4
  - Tests: E2E-08, E2E-37
- ID: R-2.10
  - Ref: [§2 b6](../KONZEPT.md#k-2-b6)
  - Requirement: Hierarchy Organization → Workgroup → Task; no separate project level.
  - Decision / interpretation: Asserted by schema test (no project table/field) and UI navigation test.
  - Comp: HUB, WEB
  - Spec: 02 §2
  - Tests: E2E-08, U-HUB-schema

## R-3 Execution devices and infrastructure

- ID: R-3.1
  - Ref: [§3 b1](../KONZEPT.md#k-3-b1)
  - Requirement: AI works on tasks on physical execution devices.
  - Decision / interpretation: Runner on a macOS machine, sessions in Lima VMs there.
  - Comp: RUN
  - Spec: 00 §1, 05
  - Tests: E2E-06
- ID: R-3.2
  - Ref: [§3 b2](../KONZEPT.md#k-3-b2)
  - Requirement: Devices can be added to an organization.
  - Decision / interpretation: Org device invitation + enrollment.
  - Comp: HUB, RUN, WEB
  - Spec: 04 §5.8
  - Tests: E2E-04
- ID: R-3.3
  - Ref: [§3 b2](../KONZEPT.md#k-3-b2)
  - Requirement: Devices can be assigned to workgroups.
  - Decision / interpretation: `device_assign` / `device_unassign` log entries + wraps.
  - Comp: HUB, WEB
  - Spec: 04 §4.7, §5.9
  - Tests: E2E-38, E2E-57
- ID: R-3.4
  - Ref: [§3 b3](../KONZEPT.md#k-3-b3)
  - Requirement: By default DFX provides its own execution servers.
  - Decision / interpretation: Platform devices certified in the platform log; auto-assigned for private orgs.
    ADR-023.
  - Comp: HUB, WEB, RUN
  - Spec: 04 §5.9, 03 §4.6.1
  - Tests: E2E-05
- ID: R-3.5
  - Ref: [§3 b3](../KONZEPT.md#k-3-b3)
  - Requirement: Users can optionally attach their own hardware.
  - Decision / interpretation: Org devices (kind `org`); an own Mac without a terminal (R-3.14).
  - Comp: RUN, HUB
  - Spec: 04 §5.8
  - Tests: E2E-04, E2E-36, E2E-56
- ID: R-3.6
  - Ref: [§3 b4](../KONZEPT.md#k-3-b4)
  - Requirement: Initially only macOS is supported.
  - Decision / interpretation: Runner refuses non-darwin hosts at start (`unsupported_os`); guest is Linux inside Lima.
    The one exception: the central executor's own Linux aarch64 host with `LOGIN_SANDBOX=container`, where the runner runs no VM (ADR-538 §2).
  - Comp: RUN
  - Spec: 05
  - Tests: E2E-04 (enrollment on the macOS runner device), U-RUN-config (non-darwin refused, R-P exception: a non-macOS host is not available in the E2E topologies), `agent-runner doctor` assertion in E2E-04
- ID: R-3.7
  - Ref: [§3 b5](../KONZEPT.md#k-3-b5)
  - Requirement: Execution in Lima VMs: one separate VM per workgroup on an execution device.
  - Decision / interpretation: VM ↔ (device, wg) 1:1.
  - Comp: RUN, GST
  - Spec: 05, 02 §4
  - Tests: E2E-11
- ID: R-3.8
  - Ref: [§3 b5](../KONZEPT.md#k-3-b5)
  - Requirement: Several tasks of the same workgroup may share the VM.
  - Comp: RUN
  - Spec: 05
  - Tests: E2E-10
- ID: R-3.9
  - Ref: [§3 b5](../KONZEPT.md#k-3-b5)
  - Requirement: … but must run in mutually isolated AI-session sandboxes.
  - Decision / interpretation: Per-session UID, systemd unit, Landlock, managed settings.
    ADR-008.
  - Comp: SBX, GST
  - Spec: 05 §4
  - Tests: E2E-10, ATK-01..ATK-40
- ID: R-3.10
  - Ref: [§3 b6](../KONZEPT.md#k-3-b6)
  - Requirement: First task in a new org/workgroup: VM and session ready in < 10 s.
  - Decision / interpretation: Measured as `first_working_at − task.created_at` (hub clock).
    Golden image + warm pool + clone fallback.
    ADR-009.
  - Comp: RUN, HUB
  - Spec: 03 §4.6.1, 07 §5.3
  - Tests: E2E-06, PERF-01, PERF-02 ; PERF-01 includes 10 runs "new workgroup in an existing org"
- ID: R-3.11
  - Ref: [§3 b7](../KONZEPT.md#k-3-b7)
  - Requirement: UI shows a countdown instead of a spinner.
  - Decision / interpretation: Countdown from `estimate_ms`.
  - Comp: WEB
  - Spec: 06 §4
  - Tests: E2E-06
- ID: R-3.12
  - Ref: [§3 b7](../KONZEPT.md#k-3-b7)
  - Requirement: On delays the actual status stays visible.
  - Decision / interpretation: Status list from session transitions; real reason (`device_offline`, `capacity_exhausted`, step + elapsed).
  - Comp: WEB, HUB
  - Spec: 06 §4, 02 §2.4.1
  - Tests: E2E-07, E2E-38
- ID: R-3.13
  - Ref: [§3 b8](../KONZEPT.md#k-3-b8)
  - Requirement: Initial server allocation: one DFX server hosts the hub, another hosts DFX cloud sessions.
  - Decision / interpretation: Expressed as roles "hub device" and "runner device" (no host names); proven by topology T2.
    Production deployment is out of scope (no deploy).
  - Comp: HUB, RUN, E2E
  - Spec: 00 §1, 07 §5
  - Tests: E2E-32
- ID: R-3.14
  - Ref: [§3 b3](../KONZEPT.md#k-3-b3), [E-03](../KONZEPT.md#e-03)
  - Requirement: Own hardware is connected without a terminal: the user's AI agent does it with one command and one system dialog; without an agent a download and a double click.
  - Decision / interpretation: Signed, versioned runner package; `agent-platform device add|remove --this-computer`; download area of the hub; maintenance daemon with updates and a way back; removal leaves nothing.
    ADR-074.
  - Comp: RUN, TOOL, HUB
  - Spec: 05 §16, 11 §8.4, 03 §2
  - Tests: E2E-56; unit suites `tests/platform/runner/install/`, `tests/platform/tool/test_ownmac.py`; manual check `manual-checks/own-device.md` (installation probe in a fresh macOS guest, steps on a real Mac)

## R-4 AI runtime and model access

- ID: R-4.1
  - Ref: [§4 b1](../KONZEPT.md#k-4-b1)
  - Requirement: Version 1 uses Claude Code as the agent software; amended by ADR-1027 (owner decision 12.12.2026): Codex (`codex-app-server`, family `openai`) and the Antigravity CLI `agy` (`antigravity-cli`, family `google`, model Gemini 4 Neon) are further allowed agent programs.
  - Decision / interpretation: Pinned version per golden, auto-update off, for every program.
    Each further program needs its own sandbox proof (ADR-021: ATK as gate per pinned version; the two layers of ADR-008) and an attested golden whose device announces `agent.codex-app-server` / `agent.antigravity-cli`; a task keeps its combination (program, family, access kind) for its whole life, without fallback (`combination_unavailable`);
    credentials only through the central model relay (ADR-538 §3, P3), except for `openai`, which takes the first program's dual path since the owner decision of 14.12.2026 (ADR-1027 amendment of that day).
    Behind the feature switch `multi_agent`.
    ADR-1027.
  - Comp: SBX, GST, HUB, RUN
  - Spec: 05, 03 §4
  - Tests: E2E-06 (Claude Code); the further programs are not yet proven
- ID: R-4.2
  - Ref: [§4 b2](../KONZEPT.md#k-4-b2)
  - Requirement: Users can deposit their own Claude subscription credentials.
  - Decision / interpretation: `claude_subscription` credential (setup token), CK-encrypted.
  - Comp: WEB, RUN
  - Spec: 04 §4.4, 03 §4.8
  - Tests: E2E-27, E2E-28, LIVE-03
- ID: R-4.3
  - Ref: [§4 b2](../KONZEPT.md#k-4-b2)
  - Requirement: … or an Anthropic API key.
  - Decision / interpretation: `anthropic_api_key` credential; injected by the gateway.
  - Comp: WEB, RUN, GST
  - Spec: 04 §4.4
  - Tests: E2E-27 (LIVE-04 optional, not run: no key by owner decision)
- ID: R-4.4
  - Ref: [§4 b3](../KONZEPT.md#k-4-b3)
  - Requirement: Reuse the existing e-mail login automation of `DFXswiss/agent` for Claude authentication.
  - Decision / interpretation: The legacy automation is IMAP (not SMTP): its mailbox helpers reused by the runner's own sign-in mail reader (INBOX only, `login/mailcode.py`); headless browser replaces the human clicks; setup-token relay as fallback.
    Enabled by default on platform devices, off by default on org devices (deliberate, bot-detection risk).
    ADR-011.
    Hermetic only (no live login).
  - Comp: RUN, DBL
  - Spec: 05
  - Tests: E2E-28
- ID: R-4.5
  - Ref: [§4 b4](../KONZEPT.md#k-4-b4)
  - Requirement: Without own credentials and own hardware: DFX servers and DFX model access via OpenRouter.
  - Decision / interpretation: Platform OpenRouter key only on platform devices.
    ADR-010.
  - Comp: RUN, GST, HUB
  - Spec: 05, 03 §4.6.2
  - Tests: E2E-27, E2E-36, LIVE-01
- ID: R-4.6
  - Ref: [§4 b4](../KONZEPT.md#k-4-b4)
  - Requirement: Initial default model: DeepSeek.
  - Decision / interpretation: `deepseek/deepseek-v4.1-flash-1017`.
    ADR-010.
  - Comp: RUN
  - Spec: 05
  - Tests: E2E-27, LIVE-01
- ID: R-4.7
  - Ref: [§4 b5](../KONZEPT.md#k-4-b5)
  - Requirement: Check compatibility of Claude Code with the chosen DeepSeek model via OpenRouter.
  - Decision / interpretation: Checked in Spike C (12 models); kept as live test of the full chain.
  - Comp: E2E
  - Spec: 07 §6
  - Tests: LIVE-01, E2E-27
- ID: R-4.8
  - Ref: [§4 b6](../KONZEPT.md#k-4-b6)
  - Requirement: Later support of other agent software is optional.
  - Decision / interpretation: **Decided**: not in v1; `agent_kind` field and a driver interface keep the door open.
    ADR-021.
  - Comp: HUB, RUN
  - Spec: 02 §2.4
  - Tests: E2E-06 (asserts `agent_kind = claude-code`)

## R-5 Encryption and trust boundaries

- ID: R-5.1
  - Ref: [§5 b1](../KONZEPT.md#k-5-b1)
  - Requirement: Confidential data (prompts, answers, whiteboards, credentials) are encrypted client-side before transfer to the hub.
  - Decision / interpretation: Browser and runner encrypt; list of confidential data in 00 §3.
  - Comp: WEB, RUN
  - Spec: 04 §4.3–§4.5
  - Tests: E2E-09, CON-03
- ID: R-5.2
  - Ref: [§5 b2](../KONZEPT.md#k-5-b2)
  - Requirement: The hub must not see confidential content in plaintext.
  - Decision / interpretation: Canary scan of the whole hub database and hub logs after full flows.
    ADR-003.
    One exception, ADR-775: the hub sees the parameters of a `loki.query`, stores its query text and relays its result in memory only.
  - Comp: HUB
  - Spec: 04 §7
  - Tests: E2E-09
- ID: R-5.3
  - Ref: [§5 b2](../KONZEPT.md#k-5-b2)
  - Requirement: The hub manages only necessary metadata and encrypted content.
  - Decision / interpretation: Exhaustive metadata list 04 §7; schema review test.
    ADR-775 adds the record of log queries (`hub.log_query`: the query text and its metadata, never a result).
  - Comp: HUB
  - Spec: 04 §7, 02 §1
  - Tests: E2E-09, U-HUB-schema
- ID: R-5.4
  - Ref: [§5 b3](../KONZEPT.md#k-5-b3)
  - Requirement: Decryption only by authorized users and authorized execution devices.
  - Decision / interpretation: Wraps only for entitled recipients (W1–W3); removed principals rotated out.
  - Comp: WEB, RUN, HUB
  - Spec: 04 §6.3, §5.10
  - Tests: E2E-31, E2E-18, E2E-72
- ID: R-5.5
  - Ref: [§5 b4](../KONZEPT.md#k-5-b4)
  - Requirement: On a DFX execution server the user trusts that server with plaintext; zero knowledge towards the hub only.
  - Decision / interpretation: Devices hold WK/OK/CK of their assignments.
    ADR-007.
    Exception ADR-775: the result of a `loki.query` passes through the hub's memory to the session.
  - Comp: RUN
  - Spec: 00 §3, 04 §2
  - Tests: E2E-05, E2E-09
- ID: R-5.6
  - Ref: [§5 b5](../KONZEPT.md#k-5-b5)
  - Requirement: Passkey login does not by itself yield an encryption key; key derivation, sharing and device distribution must be defined.
  - Decision / interpretation: PRF-based identity bundle, recovery code, scope keys with epochs, HPKE wraps.
    ADR-006.
  - Comp: WEB, RUN, HUB
  - Spec: 04 §2–§6
  - Tests: E2E-30, E2E-31, CON-02

## R-6 Live synchronisation, transparency, audit

- ID: R-6.1
  - Ref: [§6 b1](../KONZEPT.md#k-6-b1)
  - Requirement: All relevant events are stored immediately locally on the execution device in its database.
  - Decision / interpretation: Guest journal (SQLite) and runner outbox (PostgreSQL) before any network send.
  - Comp: GST, RUN
  - Spec: 02 §4, §5
  - Tests: E2E-14
- ID: R-6.2
  - Ref: [§6 b1](../KONZEPT.md#k-6-b1)
  - Requirement: … and synchronised encrypted to the hub with minimal delay.
  - Decision / interpretation: Outbox push on every new item; hints over WebSocket.
     The model-access state of a device (observed limits, the per-device DFX key's spend) follows the same outbox, plaintext metadata only ([ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md)).
  - Comp: RUN, HUB
  - Spec: 03 §6
  - Tests: E2E-14, PERF-03
- ID: R-6.3
  - Ref: [§6 b2](../KONZEPT.md#k-6-b2)
  - Requirement: Covered: prompts, answers, tool events, results, status, errors, file changes.
  - Decision / interpretation: Event kinds `prompt`, `session.output/tool/hook/file/status`, `operation.*`.
  - Comp: GST, RUN, HUB
  - Spec: 03 §7.2, §10
  - Tests: E2E-13, E2E-21, E2E-40, E2E-47, E2E-55, E2E-69
- ID: R-6.4
  - Ref: [§6 b2](../KONZEPT.md#k-6-b2)
  - Requirement: Covered: token usage, costs, context-window utilisation.
  - Decision / interpretation: Gateway usage records; OpenRouter cost from the stream; context % from model catalog.
    ADR-025.
  - Comp: GST, RUN, HUB, WEB
  - Spec: 02 §2.8, 03 §6.1
  - Tests: E2E-16
- ID: R-6.5
  - Ref: [§6 b2](../KONZEPT.md#k-6-b2)
  - Requirement: Covered: Claude subscriptions and available quotas, as far as technically readable.
  - Decision / interpretation: Usage endpoint polled per subscription credential (≥ 900 s); `quota_snapshot`.
     The operator's subscriptions are polled like every further subscription; per organization the own subscription with remaining quota and next release, or honestly "not readable" with the last observed limit time, and whether the organization may use the operator's pool,
    on the pages "My subscriptions" and "Model access" (ADR-642) and as `agent-platform quotas --org` ([ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §6); the one count of the subscriptions is the provider line of "My subscriptions" ([ADR-091](../adr/091-subscriptions-at-a-glance.md) §3b).
  - Comp: RUN, HUB, WEB
  - Spec: 02 §2.8, 03 §4.3, 05 §10.6–§10.8
  - Tests: E2E-16, LIVE-03
- ID: R-6.6
  - Ref: [§6 b3](../KONZEPT.md#k-6-b3)
  - Requirement: `agent.dfx.swiss` shows current state and time-precise events also on smartphones.
  - Decision / interpretation: Responsive UI, mobile emulation tests; event times in logs shown as absolute local `HH:MM:SS` without milliseconds, times in overviews and lists as relative time with the exact time on demand (06 §12.4, amended by [ADR-796](../adr/796-calm-pages.md) C7, rule [E-70](../KONZEPT.md#e-70); until then `HH:MM:SS.mmm`).
  - Comp: WEB
  - Spec: 06
  - Tests: E2E-29, E2E-58
- ID: R-6.7
  - Ref: [§6 b4](../KONZEPT.md#k-6-b4)
  - Requirement: Every action, change and execution is logged with actor, time, task, session, workgroup, device, target, result and changes.
  - Decision / interpretation: Hash-chained `audit` table (metadata) + reference to the encrypted event holding the change.
  - Comp: HUB, RUN
  - Spec: 02 §2.9
  - Tests: E2E-15  (asserts `audit.event_id` links to the encrypted change event), E2E-47
- ID: R-6.8
  - Ref: [§6 b5](../KONZEPT.md#k-6-b5) (proposal)
  - Requirement: Append-only event log with replay after connection interruptions.
  - Decision / interpretation: **Adopted**: append-only events, gapless outbox `origin_seq`, per-scope cursors, resume.
    ADR-013.
  - Comp: HUB, RUN, WEB
  - Spec: 03 §5, §6, 02 §3
  - Tests: E2E-14, E2E-33
- ID: R-6.9
  - Ref: [§6 b5](../KONZEPT.md#k-6-b5)
  - Requirement: Absolutely delay-free network synchronisation cannot be guaranteed.
  - Decision / interpretation: Expressed as a latency target: SSE p95 < 300 ms on LAN (the terminal target went with the terminal view, KONZEPT E-46).
    The target is a percentile of a chain and no maximum: each call of the hub in it stays within the maximum of its endpoint ([E-87](../KONZEPT.md#e-87), [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
  - Comp: HUB, WEB
  - Spec: 03 §5
  - Tests: PERF-03, E2E-14
- ID: R-6.10
  - Ref: [§6 b6](../KONZEPT.md#k-6-b6)
  - Requirement: Default view: chat with prompts and results.
  - Comp: WEB
  - Spec: 06
  - Tests: E2E-13
- ID: R-6.11
  - Ref: [§6 b7](../KONZEPT.md#k-6-b7)
  - Requirement: Additional native Claude Code session view: full live terminal output and history.
  - Decision / interpretation: The full session as text in the tab "Claude Code" (prompts, outputs, tool calls, hook decisions); [E-46](../KONZEPT.md#e-46) superseded the terminal recording of ADR-016.
  - Comp: GST, WEB
  - Spec: 05, 06
  - Tests: U-WEB-claude-code, U-HUB-text-only
- ID: R-6.12
  - Ref: [§6 b7](../KONZEPT.md#k-6-b7)
  - Requirement: Removed by [E-52](../KONZEPT.md#e-52) (was: that view is read-only; prompts are entered only via the default view).
  - Decision / interpretation: Nothing forbids typing into a session's pane: the prompt-origin hook accepts typed text as a turn without author; only while the guest delivers a registered prompt into the pane is other text refused (no mixed delivery runs).
  - Comp: WEB, GST
  - Spec: 05 §5
  - Tests: E2E-35

## R-7 Monitoring

- ID: R-7.1
  - Ref: [§7 b1](../KONZEPT.md#k-7-b1)
  - Requirement: Full resource monitoring on the levels device → Lima VM → AI session.
  - Comp: RUN, GST, HUB, MON
  - Spec: 08
  - Tests: E2E-17
- ID: R-7.2
  - Ref: [§7 b2](../KONZEPT.md#k-7-b2)
  - Requirement: CPU, RAM, storage, network, runtime, reachability, state and free capacity are visible.
  - Decision / interpretation: The device level on its one card on the page Devices, VM and session below it (ADR-760 §7).
  - Comp: RUN, HUB, WEB
  - Spec: 08, 02 §2.8
  - Tests: E2E-17, E2E-47
- ID: R-7.3
  - Ref: [§7 b2](../KONZEPT.md#k-7-b2)
  - Requirement: … and historised.
  - Decision / interpretation: Raw 7 h (48 h before HOT-37), 5-min rollups 90 d in the hub's live tables, older rows kept in their archives ([E-66](../KONZEPT.md#e-66), ADR-111 §7); Prometheus retention as in the existing stack.
  - Comp: HUB, MON
  - Spec: 02 §2.8
  - Tests: E2E-17
- ID: R-7.4
  - Ref: [§7 b3](../KONZEPT.md#k-7-b3)
  - Requirement: Reuse the monitoring stack of the private server repository, in particular Grafana and proven components.
  - Decision / interpretation: node_exporter textfile collector, Alloy push, Grafana provisioning files.
    ADR-018.
  - Comp: MON
  - Spec: 08
  - Tests: E2E-17
- ID: R-7.5
  - Ref: [§7 b4](../KONZEPT.md#k-7-b4)
  - Requirement: Monitoring systems may run separately but must be technologically consistent.
  - Decision / interpretation: Same exposition format, label and file conventions; patch for the infrastructure repo prepared, not pushed.
  - Comp: MON
  - Spec: 08
  - Tests: E2E-17
- ID: R-7.6
  - Ref: [§7 b5](../KONZEPT.md#k-7-b5)
  - Requirement: Relevant metrics are shown in `agent.dfx.swiss`.
  - Comp: WEB, HUB
  - Spec: 03 §4.11
  - Tests: E2E-17
- ID: R-7.7
  - Ref: [§7 b6](../KONZEPT.md#k-7-b6) (optional)
  - Requirement: Bottleneck warnings.
  - Decision / interpretation: **Decided, basic version in v1**: `capacity_low` flag + Grafana alert rule.
    ADR-018.
  - Comp: HUB, WEB, MON
  - Spec: 03 §4.6.2
  - Tests: E2E-17
- ID: R-7.8
  - Ref: [§7 b6](../KONZEPT.md#k-7-b6) (optional)
  - Requirement: Capacity-based task distribution.
  - Decision / interpretation: **Decided, basic version in v1**: deterministic scheduler; free capacity is a yes-or-no check of the eligibility (room for the session), and among the eligible devices the smallest occupancy once it takes the work wins, then the lowest stored load score, then the devices in turn (rule E-71 as changed on 2026-12-16).
    ADR-013, ADR-819, ADR-1452.
  - Comp: HUB
  - Spec: 03 §4.6.2
  - Tests: E2E-38

## R-8 Permissions

- ID: R-8.1
  - Ref: [§8 b1](../KONZEPT.md#k-8-b1)
  - Requirement: Persons can be added at organization level.
  - Decision / interpretation: Org invitation with role.
  - Comp: WEB, HUB
  - Spec: 04 §5.7
  - Tests: E2E-02, E2E-18, E2E-45
- ID: R-8.2
  - Ref: [§8 b1](../KONZEPT.md#k-8-b1)
  - Requirement: Persons can be added at workgroup level.
  - Decision / interpretation: `grant` for existing members; invitation with `wgs` for new persons.
  - Comp: WEB, HUB
  - Spec: 04 §4.7
  - Tests: E2E-18  (step: `grant` of an existing member at workgroup level)
- ID: R-8.3
  - Ref: [§8 b2](../KONZEPT.md#k-8-b2)
  - Requirement: Organization: member = read, admin = write; default for new members: read.
  - Comp: HUB, WEB
  - Spec: 04 §4.7
  - Tests: E2E-02 (default role member = read), E2E-18
- ID: R-8.4
  - Ref: [§8 b3](../KONZEPT.md#k-8-b3)
  - Requirement: Workgroup: read or write; in the default workgroup all members have write by default.
  - Decision / interpretation: Decided: the default-workgroup write right is not reducible in v1 (ADR-024 addendum; ADR-024 is superseded by [ADR-089](../adr/089-sessions-read-like-their-human.md), the rule stands as interpretation [A13](../KONZEPT.md#a-13), open deviation KOR-55 in [KONZEPT part D](../KONZEPT.md#d-offen)).
  - Comp: HUB, WEB
  - Spec: 04 §4.7
  - Tests: E2E-18, E2E-02
- ID: R-8.5
  - Ref: [§8 b4](../KONZEPT.md#k-8-b4)
  - Requirement: Access rights enforced technically in the backend.
  - Decision / interpretation: Hub checks every request; direct API calls in tests.
  - Comp: HUB
  - Spec: 03 §3
  - Tests: E2E-18, U-HUB-rights, E2E-45, E2E-72
- ID: R-8.6
  - Ref: [§8 b4](../KONZEPT.md#k-8-b4)
  - Requirement: … and in the user interface.
  - Decision / interpretation: Controls hidden/disabled; readers verify author rights.
  - Comp: WEB
  - Spec: 06
  - Tests: E2E-18, E2E-72
- ID: R-8.7
  - Ref: [§8 b5](../KONZEPT.md#k-8-b5)
  - Requirement: Sessions may read and discover via platform APIs everything they are authorised for: members, workgroups, tasks, status, whiteboards.
  - Decision / interpretation: MCP read tools; the session's own workgroup and the organization level (not while the workgroup is released to support, ADR-096), whoever instructs it, a process analysis too.
    ADR-089 (supersedes ADR-024) as amended by [ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md) ([E-72](../KONZEPT.md#e-72)).
  - Comp: GST, RUN
  - Spec: 03 §8.1
  - Tests: E2E-19, E2E-52, E2E-68
- ID: R-8.8
  - Ref: [§8 b5](../KONZEPT.md#k-8-b5)
  - Requirement: No blanket insight into foreign workgroups.
  - Decision / interpretation: Every workgroup but the session's own is refused (`forbidden`, a task of it `not_found`), whoever instructs it; names stay visible as organization metadata, except while the session's workgroup is released to support (ADR-096).
    ADR-089 as amended by ADR-636 (E-72 point 2C).
  - Comp: GST, RUN
  - Spec: 03 §8.1
  - Tests: E2E-19, E2E-68
- ID: R-8.9
  - Ref: [§8 b6](../KONZEPT.md#k-8-b6)
  - Requirement: Read accesses are logged too.
  - Decision / interpretation: `read.<resource>` audit rows for API and session reads; session reads name the workgroup read and the person of the turn (ADR-089 §4).
  - Comp: HUB, RUN
  - Spec: 02 §2.9
  - Tests: E2E-15, E2E-19, E2E-68, E2E-72

## R-9 GitHub

- ID: R-9.1
  - Ref: [§9 b1](../KONZEPT.md#k-9-b1)
  - Requirement: Users can connect and disconnect their GitHub account.
  - Decision / interpretation: Device flow on the execution device, or an existing GitHub token (GitHub CLI login, personal access token) checked by the execution device (KOR-25, ADR-065); disconnect removes the credential everywhere (the hub's live row goes, its metadata stays in `row_history` without the sealed token, E-66).
    A `github.*` operation without a usable connection is held up to 15 min while the task owner is asked in the task's chat (KOR-25, ADR-066).
  - Comp: WEB, RUN, HUB
  - Spec: 03 §4.8, §4.10
  - Tests: E2E-20, E2E-59, E2E-60
- ID: R-9.2
  - Ref: [§9 b2](../KONZEPT.md#k-9-b2)
  - Requirement: Authorised repository access.
  - Decision / interpretation: `github.checkout`, `github.get_pull_request`, `github.list_repositories`, `github.list_pull_requests`, `github.list_issues`, `github.get_issue` (KOR-25).
  - Comp: RUN
  - Spec: 03 §9
  - Tests: E2E-21, LIVE-02, E2E-59
- ID: R-9.3
  - Ref: [§9 b2](../KONZEPT.md#k-9-b2)
  - Requirement: Branches, commits, pushes, pull requests, issues and comments.
  - Decision / interpretation: Operation types of 03 §9 (`github.comment` on issues and pull requests; `github.create_issue`, `github.update_issue`, KOR-25; `github.update_pull_request`, HOT-30), REST/Git Data API only (one GraphQL mutation for a pull request's draft state, HOT-30).
  - Comp: RUN
  - Spec: 03 §9
  - Tests: E2E-21, LIVE-02
- ID: R-9.4
  - Ref: [§9 b3](../KONZEPT.md#k-9-b3)
  - Requirement: Rights limited to the connected account and released repositories.
  - Decision / interpretation: GitHub App installation or the connected account's access + optional workgroup repository allow-list (ADR-054).
  - Comp: RUN
  - Spec: 03 §9
  - Tests: E2E-22  (incl. `repo_not_accessible`), E2E-59, E2E-60
- ID: R-9.5
  - Ref: [§9 b3](../KONZEPT.md#k-9-b3)
  - Requirement: All actions are audited.
  - Comp: HUB, RUN
  - Spec: 02 §2.9
  - Tests: E2E-15, E2E-21
- ID: R-9.6
  - Ref: [§9 b4](../KONZEPT.md#k-9-b4) (recommendation)
  - Requirement: Check GitHub App with granular permissions.
  - Decision / interpretation: **Adopted**: GitHub App with user-to-server tokens.
    ADR-015.
  - Comp: RUN, DBL
  - Spec: 05
  - Tests: E2E-20, LIVE-02
- ID: R-9.7
  - Ref: [§9 b5](../KONZEPT.md#k-9-b5)
  - Requirement: Claude Code must not run git commands itself; GitHub actions only as controlled platform operations.
  - Decision / interpretation: No git in the sandbox (no Bash, Landlock exec allow-list); operations executed by RUN on the host.
  - Comp: SBX, RUN
  - Spec: 05 §4, 03 §9
  - Tests: E2E-23, ATK-02

## R-10 Harness, hooks, strict execution ban

- ID: R-10.1
  - Ref: [§10 b1](../KONZEPT.md#k-10-b1)
  - Requirement: Every session automatically gets a standardised harness with org, workgroup, task and session context and documented platform APIs.
  - Decision / interpretation: Fixed rules text + generated context file per session.
  - Comp: GST, SBX
  - Spec: 05
  - Tests: E2E-23
- ID: R-10.2
  - Ref: [§10 b2](../KONZEPT.md#k-10-b2)
  - Requirement: The harness states the prohibitions and the duty to request every action via `agent.dfx.swiss`.
  - Comp: SBX
  - Spec: 05
  - Tests: E2E-23
- ID: R-10.3
  - Ref: [§10 b3](../KONZEPT.md#k-10-b3)
  - Requirement: Claude Code must not run programs, scripts, shell commands, git commands, tests or builds.
  - Comp: SBX, GST
  - Spec: 05 §4
  - Tests: E2E-23, ATK-01..ATK-12
- ID: R-10.4
  - Ref: [§10 b3](../KONZEPT.md#k-10-b3)
  - Requirement: Claude Code must not start subagents.
  - Decision / interpretation: Agent/Task tools denied.
  - Comp: SBX, GST
  - Spec: 05 §4
  - Tests: E2E-23, ATK-02, ATK-03
- ID: R-10.5
  - Ref: [§10 b4](../KONZEPT.md#k-10-b4)
  - Requirement: Manipulating or circumventing hooks and security rules is forbidden.
  - Decision / interpretation: Managed settings only; settings/harness read-only; edits denied.
  - Comp: SBX, GST
  - Spec: 05 §4, §5
  - Tests: E2E-34, ATK-13..ATK-20
- ID: R-10.6
  - Ref: [§10 b3 s2](../KONZEPT.md#k-10-b3)
  - Requirement: Subagents may be requested via a controlled platform operation and started by the platform.
  - Decision / interpretation: `subagent.request`.
  - Comp: GST, RUN, HUB
  - Spec: 03 §9
  - Tests: E2E-24
- ID: R-10.7
  - Ref: [§10 b5](../KONZEPT.md#k-10-b5)
  - Requirement: Hooks block forbidden actions before execution.
  - Decision / interpretation: PreToolUse policy.
  - Comp: GST
  - Spec: 05 §5
  - Tests: E2E-23, ATK-13
- ID: R-10.8
  - Ref: [§10 b5](../KONZEPT.md#k-10-b5)
  - Requirement: The sandbox enforces the bans technically as well.
  - Decision / interpretation: OS layer alone stops every attack (fault-injected hooks).
  - Comp: SBX
  - Spec: 05 §4
  - Tests: ATK-21..ATK-32, E2E-34
- ID: R-10.9
  - Ref: [§10 b6](../KONZEPT.md#k-10-b6)
  - Requirement: Only explicitly defined, authorised actions; no arbitrary shell execution.
  - Decision / interpretation: Closed list of operation types; no exec-like type.
    ADR-012.
  - Comp: GST, RUN
  - Spec: 03 §9
  - Tests: E2E-22, ATK-33
- ID: R-10.10
  - Ref: [§10 b7](../KONZEPT.md#k-10-b7)
  - Requirement: Actions are checked deterministically and formally, not by content.
  - Decision / interpretation: Schema, allow-lists, size and pattern rules only.
  - Comp: RUN, HUB
  - Spec: 03 §8.3, §9
  - Tests: E2E-22
- ID: R-10.11
  - Ref: [§10 b7](../KONZEPT.md#k-10-b7)
  - Requirement: Execution by controlled platform components.
  - Decision / interpretation: Runner host executor outside the VM.
  - Comp: RUN
  - Spec: 00 §3.1
  - Tests: E2E-21
- ID: R-10.12
  - Ref: [§10 b8](../KONZEPT.md#k-10-b8)
  - Requirement: Blocked attempts are logged.
  - Decision / interpretation: `session.hook` events + `hook.denied` audit rows; a refusal of the kernel after an allowed call is counted per session in the monitoring (`agent_runner_session_sandbox_denials_total`, KOR-60).
  - Comp: GST, RUN, HUB
  - Spec: 02 §2.9
  - Tests: E2E-23, E2E-15, E2E-51

## R-11 Operation management and duplicate protection

- ID: R-11.1
  - Ref: [§11 b1](../KONZEPT.md#k-11-b1)
  - Requirement: Every operation requested by a session gets its own database record with unique ID, task/session reference, type, parameters, timestamp, status and result.
  - Decision / interpretation: Hub `operation` (params/result as encrypted events) + runner `operation` + guest `pending`.
  - Comp: HUB, RUN, GST
  - Spec: 02 §2.5
  - Tests: E2E-21, E2E-22
- ID: R-11.2
  - Ref: [§11 b2](../KONZEPT.md#k-11-b2)
  - Requirement: The platform validates operations formally.
  - Comp: RUN, GST
  - Spec: 03 §9
  - Tests: E2E-22
- ID: R-11.3
  - Ref: [§11 b2](../KONZEPT.md#k-11-b2)
  - Requirement: … checks permissions.
  - Decision / interpretation: H2–H4.
  - Comp: HUB
  - Spec: 03 §8.3
  - Tests: E2E-22, E2E-18
- ID: R-11.4
  - Ref: [§11 b2](../KONZEPT.md#k-11-b2)
  - Requirement: … detects obvious duplicates by deterministic rules.
  - Decision / interpretation: HMAC dedupe tags, windows per type.
    ADR-012.
  - Comp: RUN, HUB
  - Spec: 04 §4.10, 03 §9
  - Tests: E2E-22
- ID: R-11.5
  - Ref: [§11 b3](../KONZEPT.md#k-11-b3)
  - Requirement: Example: the same comment request twice for the same PR is not published twice.
  - Decision / interpretation: `github.comment` dedupe on (repo, number, sha256(body)), 24 h.
  - Comp: RUN, HUB
  - Spec: 03 §9
  - Tests: E2E-22
- ID: R-11.6
  - Ref: [§11 b4](../KONZEPT.md#k-11-b4) (optional)
  - Requirement: Idempotency key; retry rules per operation type.
  - Decision / interpretation: **Adopted**: optional `idempotency_key` that marks the same request and never replaces the dedupe fields (KOR-28); retry and window rules per type.
    ADR-012.
  - Comp: GST, RUN, HUB
  - Spec: 03 §9
  - Tests: E2E-22
- ID: R-11.7
  - Ref: [§11 b5](../KONZEPT.md#k-11-b5)
  - Requirement: Rejected and deduplicated requests are audited too.
  - Comp: HUB
  - Spec: 03 §8.3
  - Tests: E2E-22, E2E-15
- ID: R-11.8
  - Ref: [§11 b6](../KONZEPT.md#k-11-b6)
  - Requirement: PR creation: session requests `create_pull_request`; platform checks formally, creates the PR with the connected account, returns ID and URL.
  - Decision / interpretation: Type name `github.create_pull_request`.
  - Comp: GST, RUN, HUB
  - Spec: 03 §9
  - Tests: E2E-21, LIVE-02
- ID: R-11.9
  - Ref: [§11 b7](../KONZEPT.md#k-11-b7)
  - Requirement: Detailed relational PR data model deliberately deferred.
  - Decision / interpretation: **Confirmed**: PR data only in encrypted operation results.
    ADR-014.
  - Comp: HUB
  - Spec: 02 §2.5
  - Tests: E2E-21 (asserts no PR table)

## R-12 Whiteboards and notifications

- ID: R-12.1
  - Ref: [§12 b1](../KONZEPT.md#k-12-b1)
  - Requirement: One whiteboard each on organization, workgroup and task level.
  - Comp: WEB, HUB
  - Spec: 03 §4.9
  - Tests: E2E-25
- ID: R-12.2
  - Ref: [§12 b1](../KONZEPT.md#k-12-b1)
  - Requirement: No project level.
  - Comp: HUB, WEB
  - Spec: 02 §2.6
  - Tests: E2E-25
- ID: R-12.3
  - Ref: [§12 b2](../KONZEPT.md#k-12-b2)
  - Requirement: Users with write rights may edit entries.
  - Decision / interpretation: Org level: admins; wg/task level: wg writers.
  - Comp: HUB, WEB
  - Spec: 04 §4.3
  - Tests: E2E-25
- ID: R-12.4
  - Ref: [§12 b2](../KONZEPT.md#k-12-b2)
  - Requirement: Users with read rights may view them.
  - Comp: HUB, WEB
  - Spec: 04 §4.3
  - Tests: E2E-25
- ID: R-12.5
  - Ref: [§12 b3](../KONZEPT.md#k-12-b3)
  - Requirement: Changes are encrypted.
  - Comp: WEB
  - Spec: 04 §4.3
  - Tests: E2E-25, E2E-09
- ID: R-12.6
  - Ref: [§12 b3](../KONZEPT.md#k-12-b3)
  - Requirement: … synchronised immediately.
  - Decision / interpretation: SSE fan-out.
  - Comp: HUB, WEB
  - Spec: 03 §5
  - Tests: E2E-25, PERF-03
- ID: R-12.7
  - Ref: [§12 b3](../KONZEPT.md#k-12-b3)
  - Requirement: … logged with full history.
  - Decision / interpretation: Every edit is an event; history endpoint.
  - Comp: HUB, WEB
  - Spec: 03 §4.9
  - Tests: E2E-25
- ID: R-12.8
  - Ref: [§12 b4](../KONZEPT.md#k-12-b4)
  - Requirement: When creating an entry the author may trigger a notification to the authorised participants of that level.
  - Decision / interpretation: In-app notifications only.
    ADR-020.
  - Comp: WEB, HUB
  - Spec: 03 §4.9
  - Tests: E2E-26
- ID: R-12.9
  - Ref: [§12 b5](../KONZEPT.md#k-12-b5)
  - Requirement: Active cloud sessions get only a content-free ping.
  - Decision / interpretation: `ping` hint → guest notice.
  - Comp: HUB, RUN, GST
  - Spec: 03 §6.2, §8.2, 05 §9
  - Tests: E2E-26
- ID: R-12.10
  - Ref: [§12 b6](../KONZEPT.md#k-12-b6)
  - Requirement: The session decides itself whether to fetch the entry via the platform API; no automatic interruption or content delivery.
  - Decision / interpretation: Notice attached to the next hook answer; content only via `get_whiteboard`.
  - Comp: GST
  - Spec: 03 §8.2, 05 §9
  - Tests: E2E-26  (asserts a working session's turn continues without a new prompt and the tmux pane receives no input)

## R-13 Controlled subagents (idea 26)

- ID: R-13.1
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: A running session can request a subagent via the platform (e.g. PR review).
  - Comp: GST
  - Spec: 03 §9
  - Tests: E2E-24
- ID: R-13.2
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: The request is logged as its own uniquely identified operation and checked deterministically for rights and admissible parameters.
  - Comp: RUN, HUB
  - Spec: 03 §8.3
  - Tests: E2E-24
- ID: R-13.3
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: Only the platform may start the subagent; Claude Code never directly.
  - Comp: SBX, RUN
  - Spec: 05 §4
  - Tests: E2E-24, ATK-02, ATK-03
- ID: R-13.4
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: Every approved subagent is a full Claude Code session in its own sandbox with own harness, hooks, real-time sync, audit logging and resource monitoring.
  - Decision / interpretation: It keeps running across follow-up instructions of its main agent (`subagent.instruct`) until the main agent stops it (`subagent.stop`) or ends ([A10](../KONZEPT.md#a-10), ADR-088).
  - Comp: RUN, GST, SBX
  - Spec: 05
  - Tests: E2E-24, E2E-17  (asserts the child session appears in the monitoring overview), E2E-68
- ID: R-13.5
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: The new session is linked to the parent task and the requesting session.
  - Decision / interpretation: `parent_session_id`, same `task_id`.
  - Comp: HUB
  - Spec: 02 §2.4
  - Tests: E2E-24
- ID: R-13.6
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: Users can view the complete subagent session at any time in the web UI incl. its terminal view and history.
  - Comp: WEB
  - Spec: 06
  - Tests: E2E-24
- ID: R-13.7
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26)
  - Requirement: Subagents can request further subagents only via the platform.
  - Decision / interpretation: Depth counted by the hub.
  - Comp: GST, HUB
  - Spec: 03 §9
  - Tests: E2E-24
- ID: R-13.8
  - Ref: [Idee 26](../KONZEPT.md#k-idee-26) (open)
  - Requirement: Limiting parallel or nested subagents is open.
  - Decision / interpretation: **Decided**: settings of the hub with generous defaults (depth 5, 50 running per task, no total and no runtime limit; 0 = no limit), a clear message `limit_exceeded` and the situation reason `limit_reached` ([A5](../KONZEPT.md#a-5), ADR-088, supersedes ADR-017).
  - Comp: HUB
  - Spec: 03 §12
  - Tests: E2E-24, E2E-68

## R-14 Open technical decisions (KONZEPT §13)

- ID: R-14.1
  - Ref: [§13.1](../KONZEPT.md#k-13-1)
  - Decision: Passkey PRF identity bundle, recovery code, scope keys with epochs, HPKE wraps, signed membership log; the closed key model over every principal (rules KM-01 … with their vectors, gaps with their packages).
  - ADR: ADR-006, ADR-007, ADR-023, ADR-058, ADR-060; [key model](../key-model.md) (KOR-54)
  - Comp: WEB, RUN, HUB
  - Spec: 04, [key model](../key-model.md)
  - Tests: E2E-30, E2E-31, CON-02, U-DOC-key-model
- ID: R-14.2
  - Ref: [§13.2](../KONZEPT.md#k-13-2)
  - Decision: Session isolation in one VM and full execution ban: two independent layers.
  - ADR: ADR-008
  - Comp: SBX, GST
  - Spec: 05 §4
  - Tests: ATK-01..ATK-40, E2E-10
- ID: R-14.3
  - Ref: [§13.3](../KONZEPT.md#k-13-3)
  - Decision: VM start < 10 s via golden image + warm pool, clone fallback.
  - ADR: ADR-009
  - Comp: RUN
  - Spec: 05
  - Tests: PERF-01, PERF-02
- ID: R-14.4
  - Ref: [§13.4](../KONZEPT.md#k-13-4)
  - Decision: Claude Code + OpenRouter + DeepSeek compatible; costs from the stream; quotas via usage endpoint.
  - ADR: ADR-010, ADR-025
  - Comp: RUN, GST
  - Spec: 05
  - Tests: LIVE-01, LIVE-03, E2E-16
- ID: R-14.5
  - Ref: [§13.5](../KONZEPT.md#k-13-5)
  - Decision: API contracts, formal rules, idempotency windows.
  - ADR: ADR-012
  - Comp: all
  - Spec: 03
  - Tests: CON-01, E2E-22
- ID: R-14.6
  - Ref: [§13.6](../KONZEPT.md#k-13-6)
  - Decision: Device assignment, resource planning, offline/reconnect sync.
  - ADR: ADR-013, ADR-087, ADR-631
  - Comp: HUB, RUN
  - Spec: 03 §4.6.2, §4.6.5, §6
  - Tests: E2E-14, E2E-38, E2E-67
- ID: R-14.7
  - Ref: [§13.7](../KONZEPT.md#k-13-7)
  - Decision: PR tables deferred.
  - ADR: ADR-014
  - Comp: HUB
  - Spec: 02
  - Tests: E2E-21

## R-15 Repositories

- ID: R-15.1
  - Ref: [§14](../KONZEPT.md#k-14)
  - Requirement: `DFXswiss/agent-core` hosts hub, web, contracts and E2E.
  - Decision / interpretation: Integration branch `ad5f2026-agent-platform`.
    ADR-001.
  - Comp: HUB, WEB, E2E
  - Spec: 00 §5.1, §6
  - Tests: CON-04, E2E-32
- ID: R-15.2
  - Ref: [§14](../KONZEPT.md#k-14)
  - Requirement: `DFXswiss/agent` hosts runner, guest, doubles, images.
  - Decision / interpretation: Same integration branch name.
    ADR-001.
  - Comp: RUN, GST, DBL
  - Spec: 00 §5.2
  - Tests: CON-04, E2E-32
- ID: R-15.3
  - Ref: [§14](../KONZEPT.md#k-14)
  - Requirement: The monitoring stack of the private server repository is reused; changes only as prepared patches.
  - Decision / interpretation: ADR-018.
  - Comp: MON
  - Spec: 08
  - Tests: E2E-17

## R-16 Ideas 27–47, changed sentences and §16 (status)

Built after the full concept version ([E-01](../KONZEPT.md#e-01)); status from the concept audit of 2026-11-23
(gebaut = built, teils = partly, offen = open), updated by the packages since.
These rows are not yet in the E2E matrix: the package that builds a
row adds `R-` rows with their tests and replaces the row here.

- ID: K-3.5
  - Ref: [§3 b5](../KONZEPT.md#k-3-b5)
  - Requirement: Under high load several VMs per workgroup may run on several devices.
  - Status: gebaut
  - As built today: A full VM (sessions per VM, a setting) gets a second VM on the device or a VM on another assigned device – [ADR-075](../adr/075-resource-choice.md)
  - Package: KOR-41
- ID: K-10.3
  - Ref: [§10 b3](../KONZEPT.md#k-10-b3)
  - Requirement: Subagents, tests and browsers are requested only as controlled platform operations.
  - Status: gebaut
  - As built today: Subagents only by operation (R-13); test runs by the operation `test.run` ([ADR-080](../adr/080-test-runs-as-operations.md), E2E-62) and browsers by `browser.open` with the browser tools ([ADR-085](../adr/085-browser-as-platform-operation.md), E2E-66), both classed in `contracts/ops/classes.json`; the work VM is free ([E-08](../KONZEPT.md#e-08)).
  - Package: KOR-43, KOR-44
- ID: K-27
  - Ref: [Idee 27](../KONZEPT.md#k-idee-27)
  - Requirement: Temporary test VMs: every test run gets an isolated temporary Lima VM; results, logs and exit codes stored; VM removed even on failure.
  - Status: gebaut
  - As built today: Operation `test.run`: a fresh VM per run, result with exit code, summary and a log reference `{bytes, kept: "nowhere"}` (ADR-080 addendum), the VM deleted on every path; tests go through it, everything else stays free in the work VM ([ADR-080](../adr/080-test-runs-as-operations.md), [A6](../KONZEPT.md#a-6), [A8](../KONZEPT.md#a-8), [A9](../KONZEPT.md#a-9)).
  - Package: KOR-43
- ID: K-28
  - Ref: [Idee 28](../KONZEPT.md#k-idee-28)
  - Requirement: Temporary browser VMs: isolated Ubuntu VM with a browser controlled through controlled interfaces, traceable and live, removed after use.
  - Status: gebaut
  - As built today: Operations `browser.open`/`browser.close` with a temporary browser VM (torn down on close, idle, session end, task close, credit, restart;
    a failed VM is replaced on the next action), eleven browser tools for the session, every action an encrypted record entry as text, without a picture (the hub stores no pictures, ADR-085 amendment of 2026-12-12), the live picture end to end encrypted and sent only while someone watches;
    the free browser of the work VM stays unwatched ([ADR-085](../adr/085-browser-as-platform-operation.md), [A6](../KONZEPT.md#a-6), [E-09](../KONZEPT.md#e-09)); E2E-66.
  - Package: KOR-44
- ID: K-29
  - Ref: [Idee 29](../KONZEPT.md#k-idee-29)
  - Requirement: Explicit DFX support release of a workgroup (read or write), revocable, audited.
  - Status: gebaut
  - As built today: Root-signed platform role `support` bound to the person's certification, release per workgroup in the membership log by an admin or a writer, wraps per support person, revocation with rotation, support reads and writes audited and shown to the organization ([ADR-096](../adr/096-support-release.md), [A12](../KONZEPT.md#a-12));
    the support side through an agent is a decision of the owner (ADR-096 §6).
  - Package: KOR-56
- ID: K-30
  - Ref: [Idee 30](../KONZEPT.md#k-idee-30)
  - Requirement: Encryption by default without UX disadvantages; passkey the only visible release; org admins read all workgroups.
  - Status: gebaut
  - As built today: Client-side encryption, no recovery-code step ([E-13](../KONZEPT.md#e-13)); admins read every workgroup ([ADR-058](../adr/058-admins-read-every-workgroup.md)); inheritance, distribution and revocation described in the [key model](../key-model.md) (KOR-54), revocation of the agent (KOR-57) and of the support release ([ADR-096](../adr/096-support-release.md), KOR-56) built.
  - Package: KOR-34, KOR-54
- ID: K-31
  - Ref: [Idee 31](../KONZEPT.md#k-idee-31)
  - Requirement: Scale and identity hierarchy: humans, main agents and subagents distinguishable; names and GitHub usernames for main agents.
  - Status: gebaut
  - As built today: Main agents with handle `#<number>` and a sealed, renamable name (automatic from the title), subagents `#<number>.<path>`; the session knows its name and its children's; audit actors `main_agent`/`subagent` on behalf of a person; responsibility view by person with GitHub identity, paged and windowed;
    agent tool `agents …` ([ADR-095](../adr/095-main-agents-with-names.md), KOR-52); per-session GitHub identity (KOR-47, [ADR-078](../adr/078-github-identities.md)); the role (rights profile) of every session in the session tree (KOR-51, [ADR-094](../adr/094-rights-profiles-and-agent-roles.md)) ([E-02](../KONZEPT.md#e-02)).
  - Package: KOR-26, KOR-27, KOR-47, KOR-51, KOR-52
- ID: K-32
  - Ref: [Idee 32](../KONZEPT.md#k-idee-32)
  - Requirement: Autonomous-first: dashboard prioritises agent status, progress, blockers and required decisions.
  - Status: gebaut
  - As built today: Task per request, task overview ([E-21](../KONZEPT.md#e-21)); the home of an organization is the situation view: needs a decision, stuck, running, finished, across all readable workgroups, decisions taken in place, the same through `agent-platform` ([ADR-076](../adr/076-situation-view-and-attention-categories.md)).
  - Package: KOR-32, KOR-39
- ID: K-33
  - Ref: [Idee 33](../KONZEPT.md#k-idee-33)
  - Requirement: "Optimise processes" button starts an analysis session over authorised logs and metrics, no automatic changes.
  - Status: gebaut
  - As built today: The button (situation view, workgroup view; agent tool `optimize`) creates an analysis task with the read-only profile `analysis`; every session reads usage, audit, operations and metrics of its own workgroup and the organization level (ADR-636, E-72 point 2C; `get_usage`, `list_audit`, `list_workgroup_operations`, `get_metrics`, read-logged);
    the report has six sections with evidence; a person adopts it onto a whiteboard ([ADR-097](../adr/097-process-analysis.md)); E2E-73.
  - Package: KOR-53
- ID: K-34
  - Ref: [Idee 34](../KONZEPT.md#k-idee-34), [E-63](../KONZEPT.md#e-63)
  - Requirement: Any number of delegated orchestrators per user (E-63; before: exactly one), passkey release, own key per orchestrator, audit, revocation per orchestrator.
  - Status: gebaut
  - As built today: Pairing with a passkey and audit (KOR-24, [ADR-056](../adr/056-delegated-agent-access.md)); own identity as a sub-principal of its user with real revocation by rotation, and the orchestrator as a platform session on DFX hardware (KOR-57, [ADR-082](../adr/082-agent-own-identity.md));
    several at once, none replaced by another ([ADR-432](../adr/432-any-number-of-orchestrators.md)).
  - Package: KOR-24, KOR-57
- ID: K-35
  - Ref: [Idee 35](../KONZEPT.md#k-idee-35)
  - Requirement: Own hardware exclusively for a workgroup or the whole organization; capacity, not data access.
  - Status: gebaut
  - As built today: Per workgroup or for the whole organization in one step (`device_assign_org`); the device holds the keys of the workgroups it may run (said in the dialog); an own Mac is connected without a terminal (`device add --this-computer`, ADR-074, KOR-59) – [ADR-075](../adr/075-resource-choice.md)
  - Package: KOR-41
- ID: K-36
  - Ref: [Idee 36](../KONZEPT.md#k-idee-36)
  - Requirement: Every workgroup member with write access can continue a session; interventions attributed.
  - Status: gebaut
  - As built today: The session learns the verified sender of every prompt (hook line, never text), operations, sessions and consumption carry "triggered by" ([A15](../KONZEPT.md#a-15)), the queue is visible and a waiting prompt can be withdrawn ([ADR-083](../adr/083-who-speaks-in-a-shared-session.md), E2E-64).
  - Package: KOR-46
- ID: K-37
  - Ref: [Idee 37](../KONZEPT.md#k-idee-37)
  - Requirement: GitHub identities per PR and commit (author, committer, signature, co-authors), defaults per org/workgroup.
  - Status: gebaut
  - As built today: Several accounts per user, company accounts of organizations (the operator's account among them, [E-06](../KONZEPT.md#e-06)), choice per operation, session and task, defaults per workgroup and organization, author/committer/co-authors from registered identities only, own SSH signing key;
    GitHub signs no API commit of a user token (pre-study of [ADR-078](../adr/078-github-identities.md)).
    The company account of a team organization is its own GitHub App, acting as `<slug>[bot]` with short-lived installation tokens; GitHub signs its commits, made without author, committer and signature, and the person is the `Co-authored-by` trailer ([ADR-681](../adr/681-github-app-company-identity.md)).
  - Package: KOR-47, ADR-681
- ID: K-38
  - Ref: [Idee 38](../KONZEPT.md#k-idee-38)
  - Requirement: Automatic and manual choice of device and VM, deterministic (changed by [E-79](../KONZEPT.md#e-79): a customer chooses no device; only a platform operator places a single task by hand, [E-78](../KONZEPT.md#e-78)).
  - Status: teils
  - As built today: Deterministic device choice (hub) and VM choice (runner), several VMs per workgroup, a platform operator's choice as a preference, waiting states instead of refusals – [ADR-075](../adr/075-resource-choice.md) §6 as changed by #960
  - Package: KOR-41
- ID: K-39
  - Ref: [Idee 39](../KONZEPT.md#k-idee-39)
  - Requirement: Session completion and cleanup; logs, results and context kept.
  - Status: gebaut
  - As built today: Closing ends the process and frees the sandbox; the context is kept as encrypted checkpoints at the hub for `AGENT_HUB_CONTEXT_CLOSED_DAYS` (30) days after the close and stays resumable within them ([ADR-072](../adr/072-session-context-resume.md), [ADR-111](../adr/111-bounded-hub-storage.md)); the logs of its test runs and work VM jobs are kept as long.
  - Package: KOR-33
- ID: K-40
  - Ref: [Idee 40](../KONZEPT.md#k-idee-40)
  - Requirement: Full session resume of the original Claude Code session, also on another VM.
  - Status: gebaut
  - As built today: Every follow-up continues the same conversation (`claude --resume` with the same ID) from the task's checkpoint - since the ADR-072 addendum of 2026-12-12 without its workspace:
    the session checks its branches out from git again, and the note names what git did not hold - after close (within `AGENT_HUB_CONTEXT_CLOSED_DAYS`, 30 days, [ADR-111](../adr/111-bounded-hub-storage.md)), stop, failure, VM deletion,
    the switch of its paused VM to a newer golden ([ADR-093](../adr/093-workgroup-vms-follow-the-golden.md)) and on another VM or device (on another device from the final checkpoint only when it is within the limit: a final checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the [ADR-111](../adr/111-bounded-hub-storage.md) addendum of 2026-12-08, stays on the old device;
    the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is lost, or, without one, by the reported emergency path); a new AI only as the reported emergency path.
    PR → task relation as opaque tag; the button on the PR is idea 41 ([ADR-072](../adr/072-session-context-resume.md)).
  - Package: KOR-33, KOR-70
- ID: K-41
  - Ref: [Idee 41](../KONZEPT.md#k-idee-41)
  - Requirement: PR conflict auto-fix button; updates the PR branch, no automatic merge.
  - Status: gebaut
  - As built today: Pull requests per task and workgroup with a fresh conflict state ("being checked" while GitHub computes); "Fix conflicts" sends a fixed instruction to the original session (resume, ADR-072);
    `github.merge_base` merges the base into the workspace with markers, the merge commit has two parents and is verified against the preparation, fast-forward push, never a merge of the pull request ([A2](../KONZEPT.md#a-2), [ADR-084](../adr/084-fix-conflicts-by-merge-commit.md));
    the instruction asks for the push of the merge commit first and for the targeted tests with `test.run` after it (K-27, [ADR-1088](../adr/1088-the-hub-orders-the-fix-of-a-conflict-as-priority-1.md)).
  - Package: KOR-48
- ID: K-42
  - Ref: [Idee 42](../KONZEPT.md#k-idee-42)
  - Requirement: Specialised agent roles with configurable API rights.
  - Status: gebaut
  - As built today: Rights profiles per task or child as a voluntary restriction (types and read reach), enforced by hub, runner and guest, never more than the parent; built-in roles development, security, review, merge, read only;
    review verdicts, security reports, reviews and checks, `github.merge` with formal merge criteria and separate duties as workgroup settings that default to none ([A1](../KONZEPT.md#a-1), [ADR-094](../adr/094-rights-profiles-and-agent-roles.md)).
    Since [ADR-1905](../adr/1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) a session's `github.merge` is the hub's merge request of the task owner under that person's merge grant, and only the hub's executor merges (ADR-1660); the role still decides whether a session may ask.
  - Package: KOR-51
- ID: K-43
  - Ref: [Idee 43](../KONZEPT.md#k-idee-43)
  - Requirement: One main agent per task with fresh context; continuing a task uses its original session.
  - Status: gebaut
  - As built today: Own Linux user and `.claude` per task; continuation after completion built (K-40, KOR-33); reads only the own workgroup and the organization level, whoever instructs ([A11](../KONZEPT.md#a-11) as decided by [E-72](../KONZEPT.md#e-72), [ADR-089](../adr/089-sessions-read-like-their-human.md), [ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md)).
  - Package: KOR-45
- ID: K-44
  - Ref: [Idee 44](../KONZEPT.md#k-idee-44)
  - Requirement: Cloud sessions resume on another device after a device failure; temporary VMs are restarted.
  - Status: gebaut
  - As built today: Interruption after `AGENT_HUB_DEVICE_FAILOVER_SECONDS`, deterministic move with the pinned checkpoint (a checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the [ADR-111](../adr/111-bounded-hub-storage.md) addendum of 2026-12-08, stays on the old device, where the session continues after a restart with one device;
    on another device the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is lost, or, without one, by the reported emergency path), the interrupted instruction repeated, the lost session fenced; test runs cancelled and repeated by the session, their log kept where the VM survived;
    with one device: continuation after a restart ([ADR-087](../adr/087-device-failure.md), KOR-58)
  - Package: E2E-67
- ID: K-45
  - Ref: [Idee 45](../KONZEPT.md#k-idee-45)
  - Requirement: No DFX fee with own hardware and own AI access.
  - Status: gebaut
  - As built today: Own resources are never charged ([ADR-062](../adr/062-prepaid-credit-and-usage-billing.md)).
  - Package: KOR-31
- ID: K-46
  - Ref: [Idee 46](../KONZEPT.md#k-idee-46)
  - Requirement: Usage-based billing: tokens and VM seconds, attributable to task, session, workgroup and org, visible.
  - Status: gebaut
  - As built today: Tokens, session VM runtime and the runtime of work and test VMs charged by a price list ([ADR-062](../adr/062-prepaid-credit-and-usage-billing.md), [ADR-080](../adr/080-test-runs-as-operations.md), [E-15](../KONZEPT.md#e-15)–[E-17](../KONZEPT.md#e-17));
    own hardware + DFX model access (case 3) through a limited provider key per org device, booked as tokens from the provider's figures ([ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md) §7); browser VMs billed like run VMs ([ADR-085](../adr/085-browser-as-platform-operation.md) §2, [12-billing.md](12-billing.md) "Browser VMs", `src/agent_runner/workvm/browser.py`).
  - Package: KOR-31, KOR-43, KOR-44, KOR-50
- ID: K-47
  - Ref: [Idee 47](../KONZEPT.md#k-idee-47)
  - Requirement: Prepaid balance; without balance no paid resources; controlled stop, resumable.
  - Status: gebaut
  - As built today: Prepaid credit per org, controlled stop and continuation after a credit ([ADR-062](../adr/062-prepaid-credit-and-usage-billing.md), [E-14](../KONZEPT.md#e-14)).
  - Package: KOR-31
- ID: K-16
  - Ref: [§16](../KONZEPT.md#k-16)
  - Requirement: Final concept decisions and technical checks.
  - Status: teils
  - As built today: No project level, fresh context, bans, idempotency, runtime metering and balance stop ([ADR-062](../adr/062-prepaid-credit-and-usage-billing.md)) and session resume across VMs and devices (KOR-33, [ADR-072](../adr/072-session-context-resume.md)) built, the latter also after a device failure (points 5 and 7, KOR-58, [ADR-087](../adr/087-device-failure.md));
    the key model of point 7 is checked in the [key model](../key-model.md) (KOR-54) with its gaps (KOR-55, KOR-56, KOR-57, KOR-45, KOR-47).
  - Package: see above

## R-E Rules of the client (`KONZEPT.md` part B)

Younger than the concept; where they contradict it, the rule holds.
Wording, date and reference in
[`KONZEPT.md`](../KONZEPT.md#teil-b--regeln-und-entscheide-des-auftraggebers); a new rule is entered there first.
The
interpretations A1–A21 (part C) have no rows of their own; the rows above and below cite them where they apply.

- ID: E-01
  - Ref: [E-01](../KONZEPT.md#e-01)
  - Rule (short): Full concept version (47 ideas) is binding.
  - Status: gebaut
  - Where: this document, R-16
- ID: E-02
  - Ref: [E-02](../KONZEPT.md#e-02)
  - Rule (short): "Hundreds of agents" describes use, no number target; no artificial limit, clear message at capacity.
  - Status: gebaut
  - Where: [ADR-086](../adr/086-volume-resilience.md) (KOR-35, `web/e2e/volume/`), [ADR-088](../adr/088-full-subagents-and-limits-as-settings.md) (KOR-45, [A14](../KONZEPT.md#a-14), `tests/platform/fixed_limits.json`);
    model accesses: a used-up subscription is passed over within its cost class, a wait names its time and continues by itself, quotas are visible (KOR-50, [ADR-081](../adr/081-model-access-fallback-and-dfx-access-on-own-hardware.md))
- ID: E-03
  - Ref: [E-03](../KONZEPT.md#e-03)
  - Rule (short): The user only creates a passkey; their AI agent sets up everything else, incl. subscription token transfer.
  - Status: gebaut
  - Where: [ADR-056](../adr/056-delegated-agent-access.md); changed by [E-55](../KONZEPT.md#e-55): the user creates only a sign-in method of their choice ([ADR-563](../adr/563-one-account-model.md) §1)
- ID: E-04
  - Ref: [E-04](../KONZEPT.md#e-04)
  - Rule (short): An agent without passkey can do everything a human with passkey can.
  - Status: gebaut
  - Where: [ADR-056](../adr/056-delegated-agent-access.md)
- ID: E-05
  - Ref: [E-05](../KONZEPT.md#e-05)
  - Rule (short): A missing prerequisite is triggered, not explained.
  - Status: gebaut
  - Where: [ADR-066](../adr/066-held-github-operations.md) (GitHub), [ADR-079](../adr/079-no-approval-as-precondition.md) (model access, credit, device, platform access; register `15-prerequisites.md`)
- ID: E-06
  - Ref: [E-06](../KONZEPT.md#e-06)
  - Rule (short): GitHub through the operator's account for approved users.
  - Status: gebaut
  - Where: [ADR-053](../adr/053-operator-github-account.md), [ADR-054](../adr/054-repository-list-optional.md), [ADR-065](../adr/065-github-existing-token.md)
- ID: E-07
  - Ref: [E-07](../KONZEPT.md#e-07)
  - Rule (short): Operator subscriptions for approved organizations.
  - Status: gebaut
  - Where: [ADR-538](../adr/538-a-runner-is-only-hardware.md) section 5a, [ADR-090](../adr/090-every-subscription-logged-in-centrally.md) (until 2026-12-27 also [ADR-052](../adr/052-operator-subscriptions.md))
- ID: E-08
  - Ref: [E-08](../KONZEPT.md#e-08)
  - Rule (short): Work VM on request in which everything is allowed.
  - Status: gebaut
  - Where: [ADR-059](../adr/059-work-vm-on-request.md)
- ID: E-09
  - Ref: [E-09](../KONZEPT.md#e-09)
  - Rule (short): Nothing is monitored inside the work VM.
  - Status: gebaut
  - Where: [ADR-059](../adr/059-work-vm-on-request.md)
- ID: E-10
  - Ref: [E-10](../KONZEPT.md#e-10)
  - Rule (short): Work VM egress never via the site address, fail-closed; Cloudflare only on its free plans, no dedicated egress address.
  - Status: gebaut
  - Where: [ADR-059](../adr/059-work-vm-on-request.md)
- ID: E-11
  - Ref: [E-11](../KONZEPT.md#e-11)
  - Rule (short): No unnecessary restrictions; nothing must be released one by one.
  - Status: teils
  - Where: [ADR-054](../adr/054-repository-list-optional.md), [ADR-059](../adr/059-work-vm-on-request.md), [ADR-079](../adr/079-no-approval-as-precondition.md) (register with test, root-signed switches built; flipped after the owner's decision)
- ID: E-12
  - Ref: [E-12](../KONZEPT.md#e-12)
  - Rule (short): Registration only with a PRF-capable passkey.
  - Status: ersetzt
  - Where: replaced by [E-55](../KONZEPT.md#e-55): a passkey without PRF registers and signs in with a passphrase ([ADR-563](../adr/563-one-account-model.md) §6, AUTH-06); built until then: [ADR-055](../adr/055-registration-without-recovery-code-step.md)
- ID: E-13
  - Ref: [E-13](../KONZEPT.md#e-13)
  - Rule (short): No mandatory recovery-code step at registration.
  - Status: gebaut
  - Where: [ADR-055](../adr/055-registration-without-recovery-code-step.md)
- ID: E-14
  - Ref: [E-14](../KONZEPT.md#e-14)
  - Rule (short): Billing only from a balance the operator sets; no payment path; credit is only bought or distributed by the operator by hand (directly on the hub device, no public endpoint), never an automatic start credit.
  - Status: gebaut
  - Where: [ADR-062](../adr/062-prepaid-credit-and-usage-billing.md)
- ID: E-15
  - Ref: [E-15](../KONZEPT.md#e-15)
  - Rule (short): Prices as a fair market average, in configuration.
  - Status: gebaut
  - Where: [ADR-062](../adr/062-prepaid-credit-and-usage-billing.md)
- ID: E-16
  - Ref: [E-16](../KONZEPT.md#e-16)
  - Rule (short): Everything priced in USD.
  - Status: gebaut
  - Where: [ADR-062](../adr/062-prepaid-credit-and-usage-billing.md)
- ID: E-17
  - Ref: [E-17](../KONZEPT.md#e-17)
  - Rule (short): Every booking also stores its CHF equivalent from one central daily USD/CHF rate.
  - Status: gebaut
  - Where: [ADR-062](../adr/062-prepaid-credit-and-usage-billing.md)
- ID: E-18
  - Ref: [E-18](../KONZEPT.md#e-18)
  - Rule (short): Existing accounts are admitted to an organization directly.
  - Status: gebaut
  - Where: [ADR-060](../adr/060-direct-admission-of-existing-accounts.md)
- ID: E-19
  - Ref: [E-19](../KONZEPT.md#e-19)
  - Rule (short): No single-case fixes: exclude the class of fault.
  - Status: gebaut
  - Where: every package; first case [ADR-086](../adr/086-volume-resilience.md) (KOR-35, `web/e2e/volume/completeness.ts`), [ADR-079](../adr/079-no-approval-as-precondition.md) (register of prerequisites with a completeness test)
- ID: E-20
  - Ref: [E-20](../KONZEPT.md#e-20)
  - Rule (short): Community area with a group chat of all users.
  - Status: gebaut
  - Where: [ADR-069](../adr/069-community-chat.md) (KOR-26), [14-community.md](14-community.md), `tests/platform/hub/community/`
- ID: E-21
  - Ref: [E-21](../KONZEPT.md#e-21)
  - Rule (short): Task overview as a menu entry.
  - Status: gebaut
  - Where: KOR-32
- ID: E-22
  - Ref: [E-22](../KONZEPT.md#e-22)
  - Rule (short): One repository (`DFXswiss/agent`).
  - Status: gebaut
  - Where: [ADR-061](../adr/061-one-repository.md)
- ID: E-23
  - Ref: [E-23](../KONZEPT.md#e-23)
  - Rule (short): Concept and rules in one central file in the repository.
  - Status: gebaut
  - Where: [KONZEPT.md](../KONZEPT.md), `tests/platform/test_konzept.py`
- ID: E-24
  - Ref: [E-24](../KONZEPT.md#e-24)
  - Rule (short): No access layer in front of the platform; it protects itself.
  - Status: gebaut
  - Where: operation
- ID: E-25
  - Ref: [E-25](../KONZEPT.md#e-25)
  - Rule (short): No unordered protection layers: usability, speed and performance first.
  - Status: gebaut
  - Where: every package
- ID: E-26
  - Ref: [E-26](../KONZEPT.md#e-26)
  - Rule (short): AI agents are users like humans: operating the platform is simple and efficient for them.
  - Status: gebaut
  - Where: KOR-63 ([decisions](../decisions/KOR-63.md)), `src/agent_platform/connector.py`, `tests/platform/tool/test_mcp.py`
- ID: E-27
  - Ref: [E-27](../KONZEPT.md#e-27)
  - Rule (short): An AI agent can do everything, also without a human (own account by invitation, own key).
  - Status: gebaut
  - Where: [ADR-071](../adr/071-agent-own-account.md); restated by [E-55](../KONZEPT.md#e-55): every account can do everything without a passkey or a browser, the account an agent registers is an ordinary account with an access key ([ADR-563](../adr/563-one-account-model.md) §10, AUTH-07)
- ID: E-28
  - Ref: [E-28](../KONZEPT.md#e-28)
  - Rule (short): Personal message of the requester wherever someone grants access.
  - Status: gebaut
  - Where: KOR-64 ([decisions](../decisions/KOR-64.md)), `web/src/ui/screens/connect/RequesterMessage.tsx`, `contracts/log/invitation-package.json`
- ID: E-29
  - Ref: [E-29](../KONZEPT.md#e-29)
  - Rule (short): GitHub works for every customer with every repository their GitHub account can access (own account, own or third-party organization, fork).
  - Status: gebaut
  - Where: [ADR-077](../adr/077-github-every-repository.md)
- ID: E-30
  - Ref: [E-30](../KONZEPT.md#e-30)
  - Rule (short): A user sees on the home page, without choosing an organization, the remaining quota of every own model subscription (per provider a collapsible line with reset, bar and share; per subscription the source and time of its reading; nothing twice) and a page with all of them; measured centrally, visible to the owner only.
  - Status: gebaut
  - Where: [ADR-091](../adr/091-subscriptions-at-a-glance.md) on the readings of [ADR-090](../adr/090-every-subscription-logged-in-centrally.md); changed by [E-61](../KONZEPT.md#e-61) (2026-12-04, [ADR-642](../adr/642-every-view-in-one-place.md) §3): the subscriptions with what is left are on the page "My subscriptions" only, the home page links there
- ID: E-31
  - Ref: [E-31](../KONZEPT.md#e-31)
  - Rule (short): Every subscription, Claude or ChatGPT, has its own login on a platform device, is measured and renewed there, never copied to a computer of the user, and serves only the sessions its owner switches on (default: measure only).
    Sharpened by E-62: the login, measuring and renewal run in the central executor, never on a runner device ([ADR-538](../adr/538-a-runner-is-only-hardware.md) P2).
  - Status: gebaut
  - Where: [ADR-090](../adr/090-every-subscription-logged-in-centrally.md); target [ADR-538](../adr/538-a-runner-is-only-hardware.md)
- ID: E-32
  - Ref: [E-32](../KONZEPT.md#e-32)
  - Rule (short): Nothing runs on the user's computer except at most a Claude session that steers agent.dfx.swiss; everything local today (the `agent` tool with ledger, coordinator, A38, AI accounts, `knock` and dashboard, the legacy hub, the tooling that builds, checks,
    merges and releases the platform) becomes a working mode of the platform that is chosen per session or task – by a sentence in the prompt, in the web client or with the agent tool – never forced and never on by default, and is then carried out completely;
    the accesses these need (Apple signing, server access, mailboxes, subscriptions) move along without asking, services on the computer that do not come from this repository stay out.
    The one exception to "never on by default" is `coordinator`, preselected where the organization's setting names it, still the creating person's choice ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The chosen default" and "The default is a setting").
    A second one is the hub's own switch-on of `coordinator` for the tasks with an open pull request in a workgroup whose setting `hub_leads` an admin of the organization switched on, off by default ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md) addenda "The hub leads every pull request" and "Whether the hub leads is a setting of the workgroup").
  - Status: offen
  - Where: [ADR-098](../adr/098-working-modes.md) (KOR-72; build packages in its §9)
- ID: E-33
  - Ref: [E-33](../KONZEPT.md#e-33)
  - Rule (short): Independent work the platform does for a user runs at the same time, each in its own isolated environment – sessions, test runs and browsers as well as platform operations such as logging in several subscriptions; nothing forces them into a queue: what an operation needs belongs to it (every subscription has its own mailbox).
    The heavy test runs of one pull request are not independent of each other in this sense (`images/harness/topics/tests.md`).
  - Status: offen
  - Where: KOR-73
- ID: E-34
  - Ref: [E-34](../KONZEPT.md#e-34)
  - Rule (short): All self-hosted GitHub Actions runs of the DFX organisations run through agent.dfx.swiss.
  - Status: offen
  - Where: concept [16-ci-runners.md](16-ci-runners.md), decisions open (§13 there); note: one VM per job is interpretation [A20](../KONZEPT.md#a-20); host-bound jobs are not covered by it and are an open deviation (decision D-1 there, [KONZEPT part D](../KONZEPT.md#d-offen))
- ID: E-35
  - Ref: [E-35](../KONZEPT.md#e-35)
  - Rule (short): One shared capacity: no own machines for self-hosted runners next to the platform; the operator's whole server capacity belongs to agent.dfx.swiss, and a runner is obtained through the platform.
  - Status: offen
  - Where: concept [16-ci-runners.md](16-ci-runners.md) (§6.6 there); note: that the runner runs on the same devices as the work VMs is decided by [E-36](../KONZEPT.md#e-36); that it is a VM stays interpretation [A20](../KONZEPT.md#a-20) (summed up in [A21](../KONZEPT.md#a-21)); host-bound jobs: decision D-1 there, [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-36
  - Ref: [E-36](../KONZEPT.md#e-36)
  - Rule (short): CI jobs, also with foreign PR code, run on the same devices as the work VMs of the workgroups; there is no own CI device, not even inside the platform.
  - Status: offen
  - Where: concept [16-ci-runners.md](16-ci-runners.md) (§6.6, §9 there); gate U stays a recommendation (decisions D-7, D-20 there)
- ID: E-37
  - Ref: [E-37](../KONZEPT.md#e-37)
  - Rule (short): What the platform can do itself is a platform tool and needs no work or browser VM (reading a mailbox, for example); a session names the access, never sees its secret, and a VM is given only where it is really needed (operating a web page, building and testing software).
  - Status: gebaut
  - Where: mailbox: [ADR-099](../adr/099-mailboxes-read-by-the-platform.md) (KOR-74, operation `mail.find`), E2E-74
- ID: E-38
  - Ref: [E-38](../KONZEPT.md#e-38)
  - Rule (short): agent.dfx.swiss gets its own vault for the accesses of agents, separate from the operator's internal staff vault; agents use its secrets without seeing them; commissioned by E-74 (2026-12-10), with personal collections under the user's credential key.
  - Status: offen
  - Where: [ADR-101](../adr/101-agent-vault.md), built as stage S1 of [ADR-904](../adr/904-hosted-session-with-the-owners-full-capabilities.md)
- ID: E-39
  - Ref: [E-39](../KONZEPT.md#e-39)
  - Rule (short): A check for humans (picture puzzle, Cloudflare, captcha) is never circumvented and does not just end the work: the platform pauses and opens the owner a remote control of the sandbox (live picture with click and input relay, like VNC) on agent.dfx.swiss; a check for humans is answered by the person.
    Changed on 2026-12-27: the person's paired agent opens the screen for its user completely, connected (ADR-106 §3b).
  - Status: teils
  - Where: KOR-73 (subscription logins: live picture with clicks); [ADR-106](../adr/106-vnc-when-a-human-is-needed.md) (a real VNC connection to login and browser sandboxes for the owner, opened by the owner's agent or with the button on agent.dfx.swiss, §3a)
- ID: E-40
  - Ref: [E-40](../KONZEPT.md#e-40)
  - Rule (short): A signed-in browser stays signed in and unlocked across reloads, closed and reopened tabs and browser restarts until the user signs out; the sign-in renews itself while the browser is used; selectable, on by default.
  - Status: offen
  - Where: task on agent (browser device key, [ADR-006](../adr/006-passkey-prf-key-management.md))
- ID: E-41
  - Ref: [E-41](../KONZEPT.md#e-41)
  - Rule (short): A task can be recorded like a Jira ticket without an agent starting: title and description, a person, a topic, a GitHub organisation and a repository, an urgency, status todo / inProgress / completed; the task overview filters by them; an agent works only once the task is started or assigned to an agent, a request to an agent still creates a task with its agent at once.
  - Status: offen
  - Where: interpretation [A22](../KONZEPT.md#a-22); task on agent
- ID: E-42
  - Ref: [E-42](../KONZEPT.md#e-42)
  - Rule (short): A public landing page presents agent.dfx.swiss and looks roughly like dfx.swiss (login button top right, footer); it is built by an agent on Fable 5.2 that decides how to market and present the platform.
  - Status: teils
  - Where: page built at `/`, the way into the app at `/app` ([06-web.md §2.4a](06-web.md#24a-landing-page), interpretation [A23](../KONZEPT.md#a-23)); who builds it with which model: [E-53](../KONZEPT.md#e-53)
- ID: E-43
  - Ref: [E-43](../KONZEPT.md#e-43)
  - Rule (short): The first input of a task stays as it is; from the main session's start on, the task page is indistinguishable from the local Claude Code terminal: the real TUI over the whole window with one slim bar, one input only, lying in the place of the TUI's input box with the TUI's status line below, Enter sends, Shift+Enter starts a line, Esc interrupts;
    readable with the input at the bottom on a phone; the chat is a further tab; since 2026-12-02 the plain link of a task opens the tab "Details" and "Claude Code" is a tab a person chooses (owner's decision, ADR-105 addendum); since 2026-12-12 (pull request #1014) the tab stands in the app's page frame and opens at its newest line, the whole window is a choice ("Full screen");
    prompts stay signed prompts (that the terminal takes no keystrokes is removed by [E-52](../KONZEPT.md#e-52)).
  - Status: gebaut
  - Where: [ADR-105](../adr/105-claude-code-view-as-task-default.md); 06 §5.2a; evidence [acceptance/E-43](../acceptance/E-43/README.md)
- ID: E-45
  - Ref: [E-45](../KONZEPT.md#e-45)
  - Rule (short): A prompt (the first of a task and every follow-up) carries files and images besides its text: sealed end to end as separate objects at the hub in full size, written into the session's workspace with their paths named in the prompt, shown in the chat (images as images).
  - Status: gebaut
  - Where: [ADR-109](../adr/109-prompt-attachments.md)
- ID: E-46
  - Ref: [E-46](../KONZEPT.md#e-46)
  - Rule (short): The platform stores and transmits text only, like Git: no screen, terminal or video recording (no `session.terminal`, asciicast file, screencast or video) in guest, runner, hub, checkpoints, backups or web;
    Claude Code is logged as text (prompts, outputs, tool calls - since 2026-12-12 only their facts, no result text -, hook decisions, file changes as path, operation, size and digest or a Git state); existing recordings are deleted, and a check keeps a recording from coming back.
  - Status: gebaut
  - Where: supersedes [ADR-016](../adr/016-stored-read-only-terminal.md) and, as far as it rests on the recording, [ADR-105](../adr/105-claude-code-view-as-task-default.md); relapse check `tests/platform/test_text_only.py`
- ID: E-47
  - Ref: [E-47](../KONZEPT.md#e-47)
  - Rule (short): A desktop icon on the Mac starts a local agent: every double click creates a new, independent tmux session running Claude Code on the user's own computer, opens the local terminal and registers the session at agent.dfx.swiss, where it is a visible task;
    the same tmux session is watched and operated both locally (in the terminal) and in the browser, there as text only after E-46 (Claude Code's text log and a text input of its starter, no terminal recording, no keystrokes);
    closing the terminal window leaves Claude Code running, existing sessions can be reopened at any time, several run in parallel, no choice of existing sessions at start in V1.
  - Status: ersetzt
  - Where: replaced by [E-51](../KONZEPT.md#e-51) (the owner, 2026-12-02: "das kann weg"): the local session is removed, [ADR-484](../adr/484-cloud-task-window.md) section "The local session is removed"; before [ADR-308](../adr/308-local-agent-desktop-launcher.md) (LCL-01, superseded)
- ID: E-48
  - Ref: E-48, entry in [part B](../KONZEPT.md#teil-b--regeln-und-entscheide-des-auftraggebers) pending the owner's word
  - Rule (short): Every user keeps personal harness rules on agent.dfx.swiss (web and agent tool), stored centrally per user and sealed end to end; every new session of the user has them in its context without being asked – on DFX devices, own devices and in the Claude Code sessions of the user's own computer, in every repository – like a personal global `CLAUDE.md`.
  - Status: gebaut
  - Where: [ADR-344](../adr/344-personal-harness-rules.md)
- ID: E-49
  - Ref: [E-49](../KONZEPT.md#e-49)
  - Rule (short): An AI agent acting for a user has the same standing as that user: whatever the user may do on the platform, the agent may do in the same way and with the same effect (same rights, same checks, same attribution in audit, consumption and GitHub), also under an own identity of the agent;
    there is no exception, and every inequality is a defect ([ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md), E-107).
  - Status: teils
  - Where: [ADR-056](../adr/056-delegated-agent-access.md), `agent_hub/agents/scope.py`, [agent-parity.md](../agent-parity.md); open: consumption per person for an agent with its own identity ([KONZEPT part D](../KONZEPT.md#d-offen))
- ID: E-50
  - Ref: [E-50](../KONZEPT.md#e-50)
  - Rule (short): Everything a session needs – passwords, tokens, keys, connected accounts, subscriptions, settings – is stored centrally on agent.dfx.swiss and available from there on every device of the platform, without a manual step of a user or operator per device; nothing of it lives only on one device, only in one browser or only with one local agent.
  - Status: teils
  - Where: a certified platform device serves every organization with platform access without an admin ([ADR-471](../adr/471-platform-devices-serve-every-organization.md));
    the platform key gives every platform device every person's credentials ([ADR-470](../adr/470-platform-key.md)) - sharpened by [E-62](../KONZEPT.md#e-62): "centrally" means at the central executor, so the platform key on every platform device is a deviation of E-62 until the strip of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (P5, P6);
    every other deviation in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-51
  - Ref: [E-51](../KONZEPT.md#e-51)
  - Rule (short): Changed by [E-56](../KONZEPT.md#e-56): the program asks nothing and the window is a real `tmux attach` over SSH to the main session's pane; `window log` keeps the text log.
    Before: a program on the Mac desktop asks for a text that is both the text of a new task and the first prompt of its main session, as with a task created in the browser or with `task create`; the task runs completely on agent.dfx.swiss under every rule of a platform task;
    on the computer only a tmux window runs, which shows the task's text log live and from its beginning and sends further prompts; closing it, sleep or a switched-off computer never touch the session; it can be opened again for any task the person may read, also from another computer, several side by side;
    it says in words when the hub is unreachable, the task waits for a VM, the session fails, ends or waits for an answer; it replaces the local session of E-47 on the desktop, whose remains `window install` ends.
  - Status: gebaut
  - Where: [ADR-484](../adr/484-cloud-task-window.md) (CLD-01; the local session of E-47 removed, migration `0076_local_sessions_removed`); §6 Punkt 7 is removed by [E-52](../KONZEPT.md#e-52) (decided); only the `via_agent` mark of a window prompt waits for the owner's confirmation
- ID: E-52
  - Ref: [E-52](../KONZEPT.md#e-52)
  - Rule (short): The ban on typing directly into the terminal of a platform session is removed completely: no read-only rule, prompts need not come only via the standard view; text typed into a session's pane is accepted (as a turn without author).
    Nothing new is built (no typing terminal in the browser, no keys).
    Rights, the signed record of prompts, encryption and E-46 stay.
  - Status: gebaut
  - Where: [ADR-484](../adr/484-cloud-task-window.md) section "Typing into a session's terminal is allowed"; guest `agent_guest/prompts.py`; E2E-35
- ID: E-53
  - Ref: [E-53](../KONZEPT.md#e-53)
  - Rule (short): The landing page of E-42 is finished with Opus 5.5; afterwards an agent on Fable 5.2 improves it in a task of its own.
  - Status: teils
  - Where: first version built ([06-web.md §2.4a](06-web.md#24a-landing-page)); the improvement with Fable 5.2 is open
- ID: E-54
  - Ref: [E-54](../KONZEPT.md#e-54)
  - Rule (short): The required checks of a pull request in a public repository run on GitHub-hosted runners (GitHub Actions); a session's own tests, lint and formatting checks run in a test VM of `test.run`, for public and private repositories alike.
    Self-hosted runners stay off.
  - Status: gebaut
  - Where: [ADR-552](../adr/552-tests-of-public-repositories-run-on-github-actions.md): the A38 guard waives the local report where `public_ci_on_github` is set; the refusal of `test.run` and of the A38 run for a public repository is removed (addendum of 2026-12-23)
- ID: E-55
  - Ref: [E-55](../KONZEPT.md#e-55)
  - Rule (short): One account model: one identity per account and three equal, independent sign-in methods – email and password (OPAQUE, no magic link or code at sign-in), public key (access key, also in the browser), passkey (recommended; without PRF with a passphrase and a non-blocking notice) – for registration, sign-in, method management and recovery, with full parity of web and API;
    no distinction of human and agent accounts anywhere; nothing on the server opens an identity without a secret of the account; no mandatory recovery code, a plain notice when a password or passphrase is set; the invitation stays required.
  - Status: offen
  - Where: specified in [ADR-563](../adr/563-one-account-model.md) (AUTH-01): 04 §4.16–§4.18, §5.14; 03 §4.1a; 06 §3.7; 11 §13; built by AUTH-02 … AUTH-08
- ID: E-56
  - Ref: [E-56](../KONZEPT.md#e-56)
  - Rule (short): The window of E-51 is a real `tmux attach` over OpenSSH to a session's pane in its VM - the main session's, and since the change of 2026-12-04 any session of the task, a subagent's too -, exactly like a local `claude` in tmux (full screen, colours, resize, scrolling, mouse, copy and paste, all keys); Claude Code runs in the VM on the platform's subscriptions;
    `window new` asks nothing and attaches once the session's pane is there; closing, sleep or a switched-off computer never stop the session, reopening attaches again; writers attach read-write, readers read-only, nobody else; no self-built rendering or key protocol; hub and device relay the SSH bytes only and store nothing.
    Change of 2026-12-04: on a task's page every session that runs has a button "tmux starten" that opens the Terminal of the person's Mac attached to it in one click, through a URL handler registered once by `window install`.
  - Status: gebaut
  - Where: [ADR-544](../adr/544-window-ssh-tmux-attach.md) (with its change of 2026-12-04); the live transmission stores nothing and is allowed by the clarification of [E-46](../KONZEPT.md#e-46) of 2026-12-04
- ID: E-57
  - Ref: [E-57](../KONZEPT.md#e-57)
  - Rule (short): A business agent works around the clock only on the revenue of agent.dfx.swiss: an ordinary task with the working mode `business` woken on a rhythm by its driver, reading figures (no customer content, no personal data beyond need), proposing; one report mail a day to the owner's own address as the one written exception to content-free notifications;
    every change is an ordinary task the owner orders; it never spends money without the owner.
  - Status: offen
  - Where: concept only, not ordered: [ADR-640](../adr/640-business-agent.md) (proposed; steps §9, owner decisions §10)
- ID: E-58
  - Ref: [E-58](../KONZEPT.md#e-58)
  - Rule (short): Every business figure, state or rule is computed once, by the hub, and served on a route; the web client shows it and the agent tool prints the same field, neither computes it again.
    Only end-to-end sealed content, the verification of the verified log independent of the hub, and pure presentation stay in the client.
  - Status: offen
  - Where: inventory and plan in [frontend-logic-inventory.md](../frontend-logic-inventory.md), one pull request per area
- ID: E-59
  - Ref: [E-59](../KONZEPT.md#e-59)
  - Rule (short): What a pull request tests and measures says [`images/harness/topics/tests.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md).
    A full suite counts and the checks of a head start only after the defect-free Review 1 of the same head; a new head needs a new Review 1 unless the hub carried the record over to it ([ADR-2930](../adr/2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md)); markdown-only pull requests need no report; fork holds stay.
    A heavy run of a pull request starts only when every light check of the head is green ([ADR-3478](../adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
  - Status: gebaut
  - Where: [ADR-655](../adr/655-full-suite-after-review-1.md): the A38 guard refuses a local CI report whose run started before that comment, the runner holds `agent a38 run` and `agent a38 job` in `workvm_exec` and `test.run`, the CI controller holds the checks of a head (except the release pull request of a release rule, spec 16 §18.2, since 2026-12-06);
    [ADR-692](../adr/692-pull-request-ci-of-this-repository-after-review-1.md): this repository's own pull request suites on GitHub Actions wait for that comment as well.
    Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), last steps of P7): the session's guest makes the hold of `workvm_exec` and `test.run` and hands the runner the refusal code, and the central executor gives the CI controller its answer
- ID: E-60
  - Ref: [E-60](../KONZEPT.md#e-60)
  - Rule (short): Auto-merge is on by default since the owner decision of 2026-12-14 (ADR-695, merge by default): a person may set a pull request `off` (the opt-out) or stop the workgroup's switch, and a session may switch it off; a platform driver, not a model, merges every other linked pull request into an allowed base such as `develop` once every condition holds on exactly its current head;
    since ADR-1276 only one whose head is in a class that changes nothing in production;
    never into a release branch (`staging`, `main`) and never a change of the merge gate itself; people watch the releases; an agent merges the release pull request into `staging`, and only a person the one into a production branch.
  - Status: teils
  - Where: [ADR-695](../adr/695-auto-merge-per-task-and-pull-request.md) (accepted; built as §10 and the addendum "Owner decision of 2026-12-14: merge by default" say; still open there under "Not built"), runbook [auto-merge](../runbooks/auto-merge.md)
- ID: E-61
  - Ref: [E-61](../KONZEPT.md#e-61)
  - Rule (short): Hard rule: every view of a thing in the web app (an overview, a list, a figure, a form) exists in exactly one place; elsewhere at most a link to it ("Go to your AI subscriptions"), never a second rendering.
    A page holds only what belongs together; everything else is ordered in categories with subcategories (and sub-subcategories where needed).
    The cleanup changes only placement (navigation, categories, routes, links), no function, behaviour, data, design or colours; old addresses lead to the new place.
    A break of the rule is a review defect (`REVIEW.md`).
  - Status: gebaut
  - Where: [ADR-642](../adr/642-every-view-in-one-place.md): the navigation tree, every moved or removed view with its old and new place, the redirects and the check `web/tests/ui/one-place.test.tsx`
- ID: E-62
  - Ref: [E-62](../KONZEPT.md#e-62)
  - Rule (short): A runner device is only hardware that provides Lima VMs to agent.dfx.swiss: it authenticates as a device, takes orders, creates, starts, stops and deletes VMs from the golden, reports capacity, health and metrics and carries data between the platform and its VMs without being able to read or use it;
    it holds, stores, renews, measures or logs in no subscription and no credential, runs no operation with credentials and needs no login program; everything else is managed centrally by the platform, never on a runner, also on devices that run today.
  - Status: offen
  - Where: [ADR-538](../adr/538-a-runner-is-only-hardware.md); [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-63
  - Ref: [E-63](../KONZEPT.md#e-63)
  - Rule (short): A person has any number of orchestrators at once – local agents on one or more computers and orchestrators on the platform, in any mix, without an upper bound; a new one replaces none, an orchestrator ends only by an explicit revocation or the end of its platform session, and what an orchestrator wrote for the person or the organization stays valid when another one is added;
    each keeps its own keys and the person's certificate, a local agent is still released with the passkey gesture.
  - Status: teils
  - Where: [ADR-432](../adr/432-any-number-of-orchestrators.md) §1-§6 and §8-§9; the orchestrator hosted at `/orchestrator` is exactly one per user and always the same one (the owner's precision of 2026-12-07, [ADR-763](../adr/763-one-hosted-orchestrator-per-user.md), which supersedes ADR-432 §7);
    open: what happens to the extra hosted orchestrators of users who got several before (ADR-763 §4, the owner decides)
- ID: E-64
  - Ref: [E-64](../KONZEPT.md#e-64)
  - Rule (short): A GitHub step of a session acts only with a GitHub identity of its task or of the task owner, never with another person's own account, also not with that of the person who gave the instruction; without the right identity the step stops with a clear message (or waits for the owner's connection); a choice of another person's own account is refused, counted and alerted, with a test.
  - Status: gebaut
  - Where: [ADR-628](../adr/628-github-identity-of-the-task-owner.md): `credentials.acting.identity_user`, hub H2a and the task choice checked against the owner, counter `agent_runner_github_identity_foreign_total`, Grafana rule `agent-runner-github-identity-foreign`; replaces the GitHub sentence of [A15](../KONZEPT.md#a-15)
- ID: E-65
  - Ref: [E-65](../KONZEPT.md#e-65)
  - Rule (short): Whoever starts an agent (a task in the web form, `task create` or `task start` of the agent tool, `window new`) chooses its cloud model freely from every model the platform can run on the person's accesses, older ones included;
    the choice holds per task for its main session and every subagent that names no model of its own
    (change of 2026-12-11: unless the task's owner set a model for their subagents, `settings.subagent_model_id`, by default empty = like the main agent - such a subagent then runs that model, before the task's, as a required model that is never replaced),
    is visible at the task and the session and changeable for the task's next session (change of 2026-12-08: every session keeps one model and provider family for its lifetime); without a choice the person's default applies.
    The list of models comes from the platform, one source for web and tool, with the access that offers each and the reason one does not; a model the provider does not offer is listed with its reason and never replaced by another.
    Quota and billing follow the chosen model; the desktop program asks nothing (E-56).
  - Status: gebaut
  - Where: [ADR-641](../adr/641-choose-the-model-of-every-task.md): `task.model_id`, `PUT /v1/tasks/{task}/model`, `GET /v1/orgs/{org}/models`, the required model of the sessions (a running session keeps its model and provider family, [ADR-791](../adr/791-one-model-and-provider-family-per-session.md): a change applies to the task's next session), quota per model
- ID: E-66
  - Ref: [E-66](../KONZEPT.md#e-66)
  - Rule (short): The software we build and operate (hub, runner, jobs, scripts, agents) deletes, of its own accord, no data the hub received that is informative or useful in any way.
    People may delete: users their own data, administrators within their rights; the software carries out a deletion a person expressly triggers.
    A deletion the software makes of its own accord is a review defect (`CONTRIBUTING.md`, `REVIEW.md`), one a person triggered is not.
  - Status: teils
  - Where: the last contact time of a device is kept (`device_presence.disconnected_at`, hub migration `0095_device_presence_kept`); the other places where the hub deletes, decided or still open, and the places where a person's deletion is not really carried out stand in [KONZEPT part D](../KONZEPT.md#d-offen).
    The owner's decisions of 2026-12-14 and 2026-12-15 allow named deletions by hand with `agent-hub storage-cleanup` ([ADR-111](../adr/111-bounded-hub-storage.md), addenda 2026-12-14 and 2026-12-15), among them live checkpoints above 32 MiB sealed before 2026-12-11 and logs taken before 2026-12-13, both of tasks no session works on.
- ID: E-67
  - Ref: [E-67](../KONZEPT.md#e-67)
  - Rule (short): The hub stores what it needs for its work and nothing it does not: nothing GitHub holds, nothing twice, no copies of code (owner decision of 2026-12-12: a checkpoint holds no workspace, the code comes back from git; before, no copies of files of the file history; since 2026-12-26 except the read values of two lists, ADR-2784).
    A checkpoint is at most 32 MiB, a larger one stays on its runner device; logs keep their own limit.
    The hub deletes nothing of its own accord: E-66 holds, nothing of E-66 is decided here.
    The deletions by hand of the owner's decision of 2026-12-15 under E-66 may take stored checkpoints above 32 MiB sealed before 2026-12-11 and stored logs, both of tasks no session works on.
  - Status: gebaut
  - Where: [ADR-072](../adr/072-session-context-resume.md), addendum 2026-12-12: the guest exports no workspace, the runner strips every `work/` member and names the repositories by reference (`git.json` v2), the restore checks them out from git and names what git did not hold;
    [ADR-111](../adr/111-bounded-hub-storage.md), addendum 2026-12-08: the guest no longer exports `file-history` and the runner leaves it out of an older guest's archive; `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` 32 MiB per checkpoint, a larger one is refused (`413 quota_exceeded`) and the refusal deletes nothing; `AGENT_HUB_LOG_MAX_OBJECT_BYTES` bounds nothing (no log stored, ADR-080 addendum)
- ID: E-68
  - Ref: [E-68](../KONZEPT.md#e-68)
  - Rule (short): All development happens on agent.dfx.swiss: an org admin names the organization's skill source (a GitHub repository, a branch or commit and a manifest; optionally per workgroup), and every session - main session, subagent, a session started again - gets the complete set of the team's Claude Code skills pinned to a commit, read-only;
    a source that cannot be read fails loudly (session, audit, admins), never a silent start without skills; no source without an admin's setting.
  - Status: gebaut
  - Where: [ADR-433](../adr/433-organization-skill-sets.md)
- ID: E-69
  - Ref: [E-69](../KONZEPT.md#e-69)
  - Rule (short): Each user can connect a personal Telegram bot through the official Telegram Bot API to their one hosted orchestrator: Telegram is a second channel of the same conversation as the web (no separate session), only explicitly authorized Telegram accounts reach the orchestrator, the bot credentials are stored protected and appear in no conversation context or log (amended 2026-12-10:
    the platform puts the token into no conversation or log; the user's own agent connects the bot and takes the token as its user gives it, also in the chat - open owner confirmation in KONZEPT part D), the data of different users stay separate, the integration adds no working permission, and the orchestrator always answers in text only;
    step 1 is text only and usable on its own, step 2 adds voice messages (transcribed) and file uploads.
  - Status: teils
  - Where: [ADR-706](../adr/706-telegram-channel-of-the-hosted-orchestrator.md) (step 1); step 2: [ADR-835](../adr/835-telegram-voice-messages-and-files.md) - voice messages built (transcribed offline in the orchestrator's VM);
    [ADR-908](../adr/908-telegram-pictures-and-files-as-attachments.md) - pictures and files built as prompt attachments the orchestrator passes on with `--attach` (the owner decided D-835-2 on 2026-12-10); where the bridge runs (E-62) and the relation to E-57 are open owner decisions in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-70
  - Ref: [E-70](../KONZEPT.md#e-70)
  - Rule (short): Calm pages: every page opens with a compact overview; the whole list only on request, on a sub-page of its own; nothing is left out.
  - Status: teils
  - Where: [ADR-796](../adr/796-calm-pages.md), work packages in [calm-pages-work-packages.md](../calm-pages-work-packages.md)
- ID: E-71
  - Ref: [E-71](../KONZEPT.md#e-71)
  - Rule (short): Every device gets one load score in percent every 15 seconds, made of the CPU use and the RAM use of the whole device; every measurement is stored.
    Changed on 2026-12-16 ([ADR-1452](../adr/1452-all-work-symmetric-across-eligible-runners.md)): all work is distributed symmetrically across the eligible devices - new work goes to the device with the fewest active and reserved work units, the load score decides between equal occupancies, and equal devices take turns; idle work moves towards clearly less occupied devices.
    No levels, thresholds, steps or surcharges order the devices.
    Whether a device can take the session at all (online, assigned, keys, room for the VM, paid) is a yes-or-no question before the order.
    The hub alone decides; the device measures and reports.
  - Status: gebaut
  - Where: [ADR-819](../adr/819-one-load-score-per-device.md); `agent_hub.scheduler.core` (`score`, `judge`, `choose`), `agent_hub.stream.presence.record_load`, hub migration `20261210092700_device_load`, `agent_runner.vm.hostload`; 03-api.md §4.6.2, 05-runner.md §3.4
- ID: E-72
  - Ref: [E-72](../KONZEPT.md#e-72)
  - Rule (short): A session's agent acts as the agent of its task: which operations it may use and with which connections follows from the task, its workgroup and organization, never from the person whose prompt or typed text started the turn; a typed turn, a prompt of any writer and a continuation of the platform get the same access;
    the person is named only in the audit (for a typed turn the attached writer).
    The owner's own GitHub connection acts only in the workgroups the owner released it to (1B); a session reads only its own workgroup (2C); the owner's released DFX debug sign-in serves every turn of the owner's tasks (3A).
  - Status: gebaut
  - Where: [ADR-636](../adr/636-the-agent-acts-as-the-agent-of-its-task.md)
- ID: E-73
  - Ref: [E-73](../KONZEPT.md#e-73)
  - Rule (short): The hub, not the device, chooses for every session which subscription - and in general which model access - it runs on, and decides everything that follows: the move when a subscription is used up, blocked, withdrawn or no longer released, the waits and pauses, the consequences of the quota readings and the reasons people see.
    Among the subscriptions a session may use - its owner's own, the organization's and the operator's - the rule of E-73 decides; it is defined only there.
    A runner device only carries the decision out and contains no choice, ranking, estimate or fallback order; every decision is logged centrally and visible on the session.
    The first built part of E-76 (a device decides nothing).
  - Status: gebaut
  - Where: [ADR-818](../adr/818-the-hub-chooses-the-subscription-of-a-session.md), steps 1-6: the decision `agent_hub.models.access`, the order carried out by `agent_runner.model.ordered`, the architecture test `tests/platform/test_runner_decides_nothing.py`, the explanation on the session `agent_hub.models.explain` (web client and agent tool)
- ID: E-74
  - Ref: [E-74](../KONZEPT.md#e-74)
  - Rule (short): The owner can start a session on agent.dfx.swiss that reaches the same outcomes as the owner's local session, business and private alike: it keeps its sandbox and works through platform operations, its work VM and the agent vault; private sessions run in the owner's private organization, business ones in DFX; the thirteen decisions of ADR-904 apply as recommended.
  - Status: offen
  - Where: [ADR-904](../adr/904-hosted-session-with-the-owners-full-capabilities.md), stages S1-S4, the laptop bridge last
- ID: E-75
  - Ref: [E-75](../KONZEPT.md#e-75)
  - Rule (short): Every member of a workspace sees the whole use of the workspace's subscriptions (another owner's subscription the member's sessions may use through one of the member's organizations, including the operator's pool granted to it) by the sessions of those organizations: the total, every person with their name and their sessions;
    the bar chart "Token use per hour" counts everybody's use of the subscriptions the page lists, per category and provider; with the feature `workspace_usage` (ADR-896 §8, 2026-12-12) it counts every session of the active workspace on any access, the operator's pool included, per person or per access kind.
    Subscriptions outside the workspace keep the member's own use only; another organization's use of a pool subscription stays hidden.
  - Status: gebaut
  - Where: [ADR-896](../adr/896-workspace-members-see-the-use-of-the-workspace.md): `agent_hub.subscriptions.usage` (`workspace`), `agent_hub.subscriptions.hours` (`lines`), the web's "Who used how much" and `HoursChart`, `agent-platform subscriptions usage` and `hours`;
    since ADR-896 §8 `agent_hub.subscriptions.tokens`, `hub.token_usage`, the web's `WorkspaceHoursChart` and `agent-platform subscriptions workspace-hours` count every session of the active workspace on any access (as pool also the token files of the time until 2026-12-27)
- ID: E-76
  - Ref: [E-76](../KONZEPT.md#e-76)
  - Rule (short): A device of the platform (the runner on its host and the guest agent in each of its VMs) contains no logic beyond carrying out what the hub gives it: every choice, ranking, estimate, fallback, retry policy, admission or refusal by a rule of its own, schedule, election and every time limit or threshold that is policy is made centrally and sent as a result;
    the device measures and reports, executes and reports back.
    Only what physically only the device can do stays on it, and where it cannot carry out an instruction it fails visibly, never by a silent rule of its own.
    A break of the rule is a review defect (`CONTRIBUTING.md`, `REVIEW.md`).
  - Status: offen
  - Where: [ADR-820](../adr/820-a-device-decides-nothing.md); inventory, verdicts and work packages in [runner-logic-inventory.md](../runner-logic-inventory.md); the guard `tests/platform/test_runner_decisions.py` fails on every new name on the device that has the shape of a decision (the review finds the rest)
- ID: E-77
  - Ref: [E-77](../KONZEPT.md#e-77)
  - Rule (short): Anyone who knows Jira finds their way around the platform at once: a status board with drag and drop, rank, swimlanes and WIP limits; own statuses and workflows per topic in three categories with transitions, conditions and a resolution, the three existing statuses as the default workflow and the agent's state kept apart; issue types with a hierarchy and readable keys per topic;
    a backlog and sprints with story points, Scrum and Kanban; a timeline with start and due dates and dependencies; a query language, reports, dashboards with gadgets, automation rules with a record of each run, watchers and notifications, time logging, bulk edit, "Create" from everywhere and keyboard shortcuts – each also with the agent tool and the API;
    a clean design in light and dark down to a phone without anything of Atlassian's brand; existing tasks, views and imports keep working and nothing is deleted; behind a switch per environment.
  - Status: offen
  - Where: [ADR-906](../adr/906-work-management.md); packages WM-01 … WM-26 in [work-management-work-packages.md](../work-management-work-packages.md); open decisions D-906-1 … D-906-11 (D-906-6: the owner's confirmation of this entry is requested)
- ID: E-78
  - Ref: [E-78](../KONZEPT.md#e-78)
  - Rule (short): Runner devices of the platform are plain Lima VM hosts, fully interchangeable with one another: each offers compute capacity, starts and runs the VMs the hub orders and does nothing else.
    Every device runs the same runner software, with the absolute minimum of logic: it carries out the hub's commands, writes everything to its own local database, and a background process synchronizes that database completely with the hub, so a started task goes on while the hub is unreachable.
    All private keys and the whole key management lie centrally at the agent hub, never on a runner device.
    The hub makes every decision (the use of the capacity, the subscriptions, the connected accounts and services), also then.
    No further service, no configuration of one device, no credential, token or key of a service, no logic beyond that minimum, no role or identity of its own.
    No work (session, work VM, test, CI check, image build) is tied to a device; when it fails on one, another takes it over.
    No task order, ADR, runbook or review can grant an exception; what contradicts the rule today is an open deviation and is never set up anew or extended.
  - Status: offen
  - Where: `AGENTS.md`, `CONTRIBUTING.md`, `REVIEW.md`; the guard `tests/platform/test_runner_only_hosts_vms.py`; [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-79
  - Ref: [E-79](../KONZEPT.md#e-79)
  - Rule (short): A customer freely chooses exactly two things for every VM, the number of CPU cores and the RAM, and gets a VM with exactly these values; so does a CI run.
    No VM offered is larger than fits on an M6 Mac mini with 32 GB of RAM, which is also the minimum hardware of a device, so every VM offered fits every device; who needs more takes several VMs.
    The customer does not choose the device or the chip generation; a core of newer hardware costs more than one of older hardware.
    Changed by [E-84](../KONZEPT.md#e-84) (2026-12-14): cores and RAM are no longer chosen independently, only the number of packages of 1 core and 2 GiB (1, 2, 4, 8 or 12); the package price is the same on every chip generation for now.
  - Status: teils
  - Where: [ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md) (the offered sizes of 1, 2, 4, 8 and 12 cores, no device choice; the largest taking a whole device is decided but not built: it gets 24 GiB beside other VMs); open: the check of a device's minimum hardware and a price by chip generation ([KONZEPT part D](../KONZEPT.md#d-offen))
- ID: E-80
  - Ref: [E-80](../KONZEPT.md#e-80)
  - Rule (short): The DFX agent enforces the A38 quality standard on all of its work, in every target repository, adopter of A38 or not: no comment and no pull request text that does not meet the A38 format is posted (a review record only when the guard's parser counts it, a local CI report only when the guard's report gate accepts it, no record title without its machine block,
    no A38 marker in a pull request text or title; in a comment markers count also inside code, as the guard reads them), checked with the guard's own code and fail-closed;
    every review record names the model its review session ran with - provider, catalog label and model ID of a subagent session of the task as the hub records it, never a session ID -, the one checked exception of ADR-657, only in the record's title, lane and machine-block lines;
    for every task of the DFX organization also draft first, never self-Ready, a separate generated local CI report on the current head and two review records.
  - Status: teils
  - Where: `agent_runner.github.text_rules`, `text_gate`, `comments`, `a38`, `a38_report`, `a38_models`, `vendor_names`, `queries.device_api.session_models`; the organization setting and the process part are open
- ID: E-81
  - Ref: [E-81](../KONZEPT.md#e-81)
  - Rule (short): Codex (`codex-app-server`, family `openai`) and the Antigravity CLI `agy` (`antigravity-cli`, family `google`, model Gemini 4 Neon) are allowed agent programs next to Claude Code, each by the owner's subscription login or API key; their keys and logins only through the central model relay of ADR-538 §3, never through a runner device (no exception to E-62;
    for `openai` replaced by decision A of 2026-12-14, below);
    a task is pinned to its combination (program, family, access kind) for its whole life without fallback (`combination_unavailable`); every workgroup has an editable default combination.
    Amended 2026-12-14 (owner decision 14.12.2026, ADR-1027 amendment of that day): Codex runs exactly like Claude Code (same devices, session kinds, subagents, profiles, restore, orchestrators, captured tasks, analyses, model access page);
    `openai_api_key` and `openai_subscription` are owner records under `CK` with the first program's dual path (relay while online, direct otherwise), the ChatGPT plan login is allowed; kept: ATK gate per pinned binary, no subscription token in the sandbox, the program's own multi-agent, shell and sandbox off; the window is a follow-up.
  - Status: offen
  - Where: ADR-1027; behind the feature switch `multi_agent`; `google` runs only once the relay part of ADR-538 P3 that carries a model key is deployed, `openai` takes the first program's dual path (amendment of 2026-12-14;
    decision A, chosen by the owner's orchestrator and reported in the owner's platform-verified instruction of 14.12.2026 (10:05 UTC), widens the open E-62 deviation to `openai` until ADR-538 P6 under four binding conditions, E-78 addendum)
- ID: E-82
  - Ref: [E-82](../KONZEPT.md#e-82)
  - Rule (short): Whoever creates a task chooses how it is handled: to-do only (nothing starts), one session, or an orchestrator session that writes no code itself - it coordinates, starts executing subagents, accepts their results, runs the reviews and merges - and the platform, not only the prompt, refuses it every operation and tool that writes or runs code.
    The models of the three roles (orchestrator, executor, single session) are a setting of each organization; a new organization starts with DFX's setting.
  - Status: teilweise
  - Where: [ADR-1012](../adr/1012-task-handling-to-do-session-or-orchestrator.md): `agent_hub.handling`, the computed built-in profile `task_orchestrator` (`agent_hub.profiles`), the guest's withheld file tools; behind the feature switch `task_handling` (`src/agent_hub/features.json`);
    with the agent programs of E-81 (ADR-1012 §7) an orchestrator session runs the first and the second program, a workgroup default combination with a model precedes the role model, and a role model applies only where the task's combination allows it
- ID: E-83
  - Ref: [E-83](../KONZEPT.md#e-83)
  - Rule (short): The hub itself monitors every core repository of `docs/a38.md` continuously and without a manual step, with a read-only GitHub App of its own: every change of a pull request is in its database at once, always current, and it answers how many are open and which have a merge conflict within the maximum of the endpoint; no other device reads GitHub for it.
  - Status: offen
  - Where: [ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) (design and split into pull requests)
- ID: E-84
  - Ref: [E-84](../KONZEPT.md#e-84)
  - Rule (short): Lima VM capacity is sold only in packages of 1 CPU core and 2 GiB RAM, offered only as 1, 2, 4, 8 or 12 cores (the size table of class M6 in `contracts/vm/packages.json`, one table per class, which the owner can change); the public calculator rounds up to the next offered size and says so.
    In class M6 the 12-core size is to get all the RAM of the device's VM budget instead of 24 GiB (a Mac mini M6: 28 GiB today) and occupy a whole device, at the same price of 12 packages and 15 GiB disk per core: decided, not built - until the follow-up it gets 24 GiB beside other VMs, and the public route states 24 GiB; class M5 has no 12-core size.
    Every package brings 15 GiB disk free of charge; the disk follows from the cores, is never chosen on its own, has no own price and is not overbooked on a device of class M6.
    Every request for a VM states the number of cores N, the only size input; RAM and everything else follow, and a request without cores, with a number of cores that is not offered or with RAM or disk that does not belong to the size is refused without rounding, fallback or default.
    Session, work, test, browser, subagent and pool VMs and CI runs for GitHub are treated identically.
    The price is 0.072 USD per package and hour held, calculated so that one device and its electricity for a year equal the income of a year at 25 % utilisation after a 10 % referral; overbooking is not ordered yet.
    How the referral is paid is rule E-85 (pull request #1104), and how a whole Mac mini is booked is rule E-86 (pull request #1106).
    A dedicated Mac (a whole Mac mini) costs per hour exactly what a VM of 12 packages costs (12 × 0.072 = 0.864 USD), derived from the package price, never a second number.
    Sizes, RAM and disk belong to a device class the hub keeps per device, one size table per class: class M6 (above) is the only class sold, offered and priced;
    class M5, the operator's own devices, has the sizes 1, 2, 4, 8 and 16 cores (2 GiB per core up to 8, 48 GiB at 16; disk 15, 30, 60, 120, 240 GiB - 15 GiB per core as on class M6, owner decision of 2026-12-19, ADR-1085 addendum of that day),
    is handed out several times over as today without the disk-sum check, so its devices hold no fewer VMs than before, and is never charged and never offered to another organization; the hub stores the class per device, derived once from its chip and set by a platform operator, and no member or device names it.
    A class is one configured entry of the catalogue (size table, sold, handed out several times over; its price in the price list by class); a device of an undefined class gets no VM until the operator sets a defined class.
    Exactly one class is sold today: a new class that is not sold needs no code change; a second sold class needs a code change in `agent_hub.vm_size`, the refusal sentence and the contract `vm_cpus_sold`.
    Every consumption, in every class and also on own devices never charged, is computed and recorded with its USD equivalent at the hub's market prices; real costs (charged, class M6) and computed costs stay apart.
  - Status: teils
  - Where: [ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md); the price list of 2026-12-14 is not in force and billing is not switched on (a separate order of the owner); the 12-core VM with all the device's VM memory on a device of its own is decided but not built ("What stays open")
- ID: E-85
  - Ref: [E-85](../KONZEPT.md#e-85)
  - Rule (short): Whoever brought a customer to the platform receives 10 % of every VM charge of that customer that purchased credit paid, as platform credit, without a time limit; token charges, operator credit and referral credit earn nothing, and nothing is credited retroactively.
  - Status: gebaut
  - Where: [ADR-1104](../adr/1104-referral-credit.md): `agent_hub.billing.referral`, `agent_hub.billing.credit.settle`, hub migration `20261214090514_referral_credit`; behind the feature switch `referral` (`src/agent_hub/features.json`)
- ID: E-86
  - Ref: [E-86](../KONZEPT.md#e-86)
  - Rule (short): A whole Mac mini is booked by a workgroup for at least 24 hours (Apple's macOS licence, section 3A(ii)) and charged for at least 24 hours to its organization; inside the booking one session of the workgroup holds it and any other session of the workgroup takes it at any time, without a new minimum and without an erase; it never goes to another workgroup during the booking.
  - Status: teilweise
  - Where: [ADR-1106](../adr/1106-whole-mac-mini-booked-24-hours-per-workgroup.md): `agent_hub.macbooking`, `agent_hub.billing.mac`, `agent_hub.scheduler.load`, `agent_runner.mac.manager`, `web/src/ui/screens/wg-settings/MacBookingSection.tsx`, `agent-platform wg mac-booking`; behind the feature switch `mac_booking` (`src/agent_hub/features.json`).
    Open: conditions (i) and (iv) of the licence's section 3A in the platform's terms of service
- ID: E-87
  - Ref: [E-87](../KONZEPT.md#e-87)
  - Rule (short): Every endpoint of the hub has its own maximum response time, 500 ms by default, more only with a written reason; every request stays within it, measured at the hub (ADR-1191 section 2), and every database statement within the default or its endpoint's higher maximum; longer work is rebuilt, no call is exempt, and one over its maximum is a bug with a pull request of its own.
  - Status: offen
  - Where: [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md) (the maximum per endpoint), [ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) (measure, allowed rebuilds, requirements of the enforcement); the contradictions in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-88
  - Ref: [E-88](../KONZEPT.md#e-88)
  - Rule (short): A runner device runs CI jobs, the sessions of tasks and Ubuntu VMs, plus only what these strictly need; every other activity is coordination and runs on the hub only, which decides and carries it out with its own GitHub credentials and rate-limit budget, shows every read failure with GitHub's error and the quota, and has no device fallback.
  - Status: offen
  - Where: [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (rule, boundary, decisions D-2 to D-7 taken by the orchestrator on 2026-12-15 under the owner's mandate, decision D-1 decided by the owner on 2026-12-18 for the merge, ADR-1660, and open for checks, statuses and actions);
    [runner-coordination-inventory.md](../runner-coordination-inventory.md) (jobs, modules, work packages P1 to P12); the guard `tests/platform/test_runner_coordination.py`
- ID: E-89
  - Ref: [E-89](../KONZEPT.md#e-89)
  - Rule (short): A device whose running runner is below the runner version the hub release expects, or names none, gets no new work from the hub (sessions, moves, subagents, handed operations); running work goes on, other work waits `device_outdated` and is never placed on the old device, and the device lists show `below_minimum_version` with both versions.
  - Status: gebaut
  - Where: [ADR-1299](../adr/1299-no-work-for-a-device-below-the-minimum-runner-version.md): `agent_hub.device.runner_version`, `agent_hub.scheduler.core` (point 1a), `agent_hub.scheduler.load`, `agent_hub.operations.placement`, `agent_hub.central.store.route_operation`, `agent_runner.sync.ws.RUNNER_VERSION`, hub migration `20261215141500_device_runner_version`; no feature switch
- ID: E-90
  - Ref: [E-90](../KONZEPT.md#e-90)
  - Rule (short): Four separate environments: the session (control), the Ubuntu development VM of `workvm_exec` (1 core without a size), short-lived test VMs of `test.run` for every agent test, lint and formatting check, and independent CI; a `workvm_exec` of a test program the hub names is refused and names `test.run`.
  - Status: gebaut
  - Where: [ADR-1594](../adr/1594-agent-tests-run-in-test-vms.md): `agent_hub.sessions.test_rule`, device-state field `test_rule`, `agent_runner.workvm.test_rule`, `WorkVms._test_vm_only`, `images/harness/RULES.md`; switch `tests_in_run_vm` (`src/agent_hub/features.json`)
- ID: E-91
  - Ref: [E-91](../KONZEPT.md#e-91)
  - Rule (short): For the same user, every platform action on agent.dfx.swiss is available alike to a locally connected agent (Claude Code, Codex or another program) and to the hosted orchestrator, with the same capabilities, scope, approvals and results; the connection origin alone never grants or denies one, and personal confirmations and hardware-backed proofs stay required of both alike.
    Both orchestrators of a user have the same mission, and the hosted one has every right it needs.
  - Status: offen
  - Where: [ADR-1750](../adr/1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) (rule, scope, gaps G1 to G8 in section 4); [ADR-2807](../adr/2807-both-orchestrators-of-a-user-have-the-same-mission.md) and [orchestrator-mission.md](../orchestrator-mission.md) (the mission); the gaps in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-92
  - Ref: [E-92](../KONZEPT.md#e-92)
  - Rule (short): Every VM is self-contained, and whether two VMs run on one device or on two makes no difference to interfaces, data, authorization, isolation, lifecycle or results; the hub places each VM on its own on the least loaded eligible device and reassigns only that VM, automatically, when the device cannot admit it, never by moving its session;
    no shared host path, implicit access, runner-local state, location or local credential; the same workspace with uncommitted changes, exactly once, no code copy at the hub.
  - Status: offen
  - Where: [ADR-1774](../adr/1774-every-vm-is-self-contained-and-placed-independently.md) (rule, scope, gaps V1 to V10 in section 5, acceptance on one and on two devices in section 6); the gaps in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-93
  - Ref: [E-93](../KONZEPT.md#e-93)
  - Rule (short): Only the central, independent background synchronizer reads GitHub; the Agent database is the sole authoritative source of GitHub data for the whole platform, served to every client by the Agent API alone, and no step of a check, approval, execution, retry or verification triggers a GitHub read.
    Missing, stale or inconsistent facts are synchronization blockers in the database.
    All open pull requests are reassessed completely and periodically (and promptly on relevant changes) into one persisted decision with head, rule version and every blocker.
    Only central executors write to GitHub, and the merge executor sends only the approved merge command for the exact checked head and, where the base changed a file of the pull request meanwhile, the merge of the base into that head (ADR-1660 section 4), and confirms success through synchronized database facts.
  - Status: offen
  - Where: no ADR yet; the gaps in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-94
  - Ref: [E-94](../KONZEPT.md#e-94)
  - Rule (short): The hub subscribes to every webhook event GitHub offers the platform without cost, accepts every delivery of them and stores each one completely, unchanged and in the clear in the Agent database, for every repository.
    Accepting and storing comes first; using the stored deliveries is a later step that never decides whether a delivery is accepted or stored.
    Only a delivery signed for an active hook is accepted, no stored delivery is deleted, and every call stays within its maximum.
  - Status: teils
  - Where: [ADR-1937](../adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md) (concept of step 1, packages W1 to W4); the gaps in [KONZEPT part D](../KONZEPT.md#d-offen).
    W1 is built (#1964): every event accepted and stored whole and in the clear in `hub.github_delivery_raw`, the readers fed after the commit by the job `webhooks.relay`.
    W2 to W4 and the body limit of section 4.6 are open.
- ID: E-95
  - Ref: [E-95](../KONZEPT.md#e-95)
  - Rule (short): Every subscription, of a person or of an organization, is measured and renewed only by the central executor on the hub host; once one measures, no other device does, and among devices only central executors read an organization's key.
    No interim: no transfer back to a person and no runner device with an organization's key.
  - Status: offen
  - Where: [ADR-1892](../adr/1892-subscriptions-owned-by-an-organization.md) section 6 and [ADR-538](../adr/538-a-runner-is-only-hardware.md) (amendments of 2026-12-21); activation in [central-executor.md](../runbooks/central-executor.md) section 13; the gap in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-96
  - Ref: [E-96](../KONZEPT.md#e-96)
  - Rule (short): On the macOS of a runner device runs at most one very small program, the launcher, which starts, stops and deletes Lima VMs for the hub and reports their states, the capacity and its health; nothing else of the platform runs there.
    All other agent logic runs on the hub wherever possible and inside a Lima VM where it must be on the device; the worst case of any failure is one blocked VM, never a blockage of macOS.
  - Status: offen
  - Where: [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (rule, launcher, hard limits with their tests, decisions, open points); inventory and work packages ML-01 to ML-22 in [runner-host-inventory.md](../runner-host-inventory.md); the gap in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-97
  - Ref: [E-97](../KONZEPT.md#e-97)
  - Rule (short): While the switch `work_vm_one_core_all` is on, every work VM has exactly one core; a larger request or declaration is refused, never rounded, and the hub's admission of work starts refuses a larger start of the kind `work` whatever the device asks, unless the session has a running `test.run` of that device.
    This rule does not touch the test VM of `test.run` (counted in by a wrong reading of the owner's words, corrected on 2026-12-24), or the VM of a CI check, which keep their cores; the VM of a login is an ordinary work VM (E-110).
  - Status: gebaut
  - Where: [ADR-2054](../adr/2054-every-work-vm-has-one-core-test-run-included.md): `agent_hub.sessions.work_cap`, `agent_hub.capacity.starts`, `agent_runner.workvm.work_cap`, `agent_runner.workvm.session_request`; switch `work_vm_one_core_all` (`src/agent_hub/features.json`)
- ID: E-98
  - Ref: [E-98](../KONZEPT.md#e-98)
  - Rule (short): A session that is unsure of the right method evaluates the existing solutions, decides by the principle "consistent with what exists, and professional", records the decision and goes on; it does everything it can do and comes to a standstill only when that is done.
    No session asks a question or hands anything to a person; what a protection makes technically impossible for it, it reports in one plain sentence nothing waits for ([ADR-2911](../adr/2911-sessions-ask-nothing-open-steps-for-a-person.md)); a subagent reports to its main agent.
  - Status: offen
  - Where: [ADR-2194](../adr/2194-sessions-work-their-task-through-to-the-end.md): `images/harness/RULES.md` (section "Work your task through to the end"); the refusals of ADR-2911 without a switch, the continuation of an early stop behind the switch `work_through` (`src/agent_hub/features.json`)
- ID: E-99
  - Ref: [E-99](../KONZEPT.md#e-99)
  - Rule (short): Where `claude-opus-5-5` was the platform's default for a session without a chosen model, it is `claude-opus-5-6`: the catalog's `first_program_defaults.opus` and DFX's executor and single-session model; the value is the hub's, every explicit or stored choice stays, and the Sonnet, Haiku and Fable defaults stay.
    The catalog names per model the guest change a VM's golden needs for its program to know the model; the runner passes such a model to no guest without it - a required model fails the start visibly, a role model as well because the hub binds it with the session's first order, and only an unbound preference is left out.
    The release that brings the rule ships with the former values (`claude-opus-5-5`); `claude-opus-5-6` becomes the default with a later change, once every runner device is updated and no VM of an older golden lives.
    The rollout was carried out on 2026-12-24 (#2367), and `claude-opus-5-6` is the default.
  - Status: built
  - Where: [decisions/CLI-355.md](../decisions/CLI-355.md) decision 9, amendment of 2026-12-23; [ADR-1012](../adr/1012-task-handling-to-do-session-or-orchestrator.md) (amendment of 2026-12-23); `agent_hub.handling.settings.DEFAULTS`, `agent_hub.config.ModelCatalog.guest_changes`, `agent_hub.models.decisions`, `agent_runner.sessions.start.known_model`
- ID: E-100
  - Ref: [E-100](../KONZEPT.md#e-100)
  - Rule (short): The subscriptions of all agent programs are treated the same in every part of the platform: no path, right, limit, state, text or figure exists for one program only, and a technical difference of a provider stays behind the same commands, routes, states and screens.
  - Status: offen
  - Where: [ADR-3383](../adr/3383-one-registry-names-the-subscription-kinds.md): `contracts/subscriptions/kinds.json`, `scripts/subscription_kinds.py`; what is still to be repaired stands in `tests/platform/subscription_kinds/`
- ID: E-101
  - Ref: [E-101](../KONZEPT.md#e-101)
  - Rule (short): agent.dfx.swiss shows only data that lies in the central database of the hub exactly as it is shown: nothing a page shows is computed or fetched from another system when the page asks for it, neither by the client nor by the hub; the hub computes and fetches in the background and stores the result.
  - Status: offen
  - Where: `CONTRIBUTING.md` ("Priority 1 owner rules", "The frontend shows what the database holds"), `REVIEW.md` ("A page shows only what the database holds")
- ID: E-102
  - Ref: [E-102](../KONZEPT.md#e-102)
  - Rule (short): Everything the owner can do directly on github.com is also technically possible through agent.dfx.swiss, the bypass of a check as an administrator included; the platform is never stricter than GitHub for carrying out merges and comparable actions.
  - Status: built
  - Where: [ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md): `agent_hub.personacts`, `agent_runner.github.person_act`; `CONTRIBUTING.md` ("Priority 1 owner rules", "A person's own act")
- ID: E-103
  - Ref: [E-103](../KONZEPT.md#e-103)
  - Rule (short): The platform alone decides who reaches a repository: only what an admin of the organization assigned to a workgroup is reachable, an empty list means nothing, the hub decides for every GitHub identity, path by path with the packages, new repositories are for admins only, members can ask for access, and the rollout restores today's state.
  - Status: offen
  - Where: [ADR-3765](../adr/3765-the-platform-decides-who-reaches-a-repository.md); the packages RA-01 to RA-12 in [repository-access/specification.md](../repository-access/specification.md)
- ID: E-104
  - Ref: [E-104](../KONZEPT.md#e-104)
  - Rule (short): The implementer and Review 1 of a pull request always run on the same agent program; a Review 1 requested without a model runs on the implementer's program by itself, and Review 2 is unchanged.
  - Status: built
  - Where: [ADR-4487](../adr/4487-review-1-runs-the-implementers-agent-program.md): `agent_hub.agents.implementer`, `agent_hub.operations.register`; `REVIEW.md` ("How a review is given")
- ID: E-105
  - Ref: [E-105](../KONZEPT.md#e-105)
  - Rule (short): Anything that alters what the user sees must appear in the open app within one second, pushed from the source to the page and never fetched by an interval; a periodic comparison may only detect lost events, and a Reload has to start a fresh comparison with the source immediately.
  - Status: offen
  - Where: `CONTRIBUTING.md` ("Hard rule: every event reaches the user in under one second, event-based"), `REVIEW.md` ("Hard rule: every event reaches the user in under one second"), `README.md`
- ID: E-106
  - Ref: [E-106](../KONZEPT.md#e-106)
  - Rule (short): The state "working" of a task, a session or a subagent needs proof that a turn or an operation is running at that moment; a wait appears as a wait, with its cause and its beginning, never as work, as idle or as finished; what the platform does not know appears as unknown; and all surfaces agree.
  - Status: teils
  - Where: built but for a test of a runner of an older version, shown as unknown ([KONZEPT part D](../KONZEPT.md#d-offen)); [ADR-4759](../adr/4759-a-wait-has-a-state-of-its-own.md): `agent_hub.sessions.work`, `agent_hub.sessions.derive`, `agent_hub.attention.derive`; `CONTRIBUTING.md` and `REVIEW.md` ("Hard rule: a wait is never presented as work")
- ID: E-107
  - Ref: [E-107](../KONZEPT.md#e-107)
  - Rule (short): An agent with full access is never refused, limited, delayed or silently ignored where its person is not; the same action has the same effect with its follow-up effects, no step goes back to the person, and no command reports success when a part was refused.
    There are no exceptions, the agent's own signature takes the place of a gesture, and parity is measured by the effect.
  - Status: offen
  - Where: [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) (rule, guards, the steps still to be opened); [agent-parity-inventory](../agent-parity-inventory/README.md); the rule texts of `CONTRIBUTING.md` and `REVIEW.md` come with pull request #4876
- ID: E-108
  - Ref: [E-108](../KONZEPT.md#e-108)
  - Rule (short): The rules documents of a repository (every file in the top-level `rules/`, `CONTRIBUTING.md`, `REVIEW.md`, `AGENTS.md`) change only in a pull request that changes no file that is no rules document, and each such pull request needs an admin's release of exactly its head; there is no general release.
  - Status: built
  - Where: `docs/a38.md` ("Rules documents"); the hub's reasons `rules_mixed` and `rules_release` (pull request #4767)
- ID: E-109
  - Ref: [E-109](../KONZEPT.md#e-109)
  - Rule (short): An agent gets a job, does it and is ended by the hub; its conversation and its result lie in an archive at the hub, nothing is paused, the runner device is left as it was before the agent started, and a follow-up starts a new agent from the archive.
    The rule holds for every agent, a subagent and a main session alike.
  - Status: offen
  - Where: [ADR-5806](../adr/5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (the readings, the ten ordered steps, the open points); the built state is in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-110
  - Ref: [E-110](../KONZEPT.md#e-110)
  - Rule (short): A subscription login runs in an ordinary work VM of a runner device, never on the hub host, with no kind of VM and no proxy of its own; a check for humans opens its native screen to the person, and the VM is deleted after the login.
    It takes its room from the existing pool and queue of the work VMs, so logins have no capacity bound of their own (memory, how many run at the same time, a pool or a queue); a limit on how often the platform repeats its own login after failures is no such bound.
  - Status: teils
  - Where: [ADR-538](../adr/538-a-runner-is-only-hardware.md) section 2a: `agent_hub.requests.purposes`, `agent_hub.requests.store`, `agent_runner.login.sandbox`, `agent_runner.workvm.manager` (`obtain_login`), `agent_runner.quota.own_logins`; what is still in the tree is in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-112
  - Ref: [E-112](../KONZEPT.md#e-112)
  - Rule (short): A test VM and a work VM are deleted completely when their work has ended; a work VM its session expressly ordered kept is stored centrally and opens again on any device; context, history and local files of every agent session are synchronized to the central store automatically and always.
    Git data lies in the Git mirror, and nothing is stored twice.
  - Status: offen
  - Where: [ADR-5898](../adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) (the readings, the ten ordered steps, the open points); the built state is in [KONZEPT part D](../KONZEPT.md#d-offen)
- ID: E-113
  - Ref: [E-113](../KONZEPT.md#e-113)
  - Rule (short): The software on the operating system of a runner device creates, starts, stops and deletes Lima VMs on the hub's order and reports them; it never chooses the VM of a session, never judges the room of a VM for a session and never admits, refuses, defers or moves a session.
    The hub names the VM in every order, the software inside the VM manages its sessions, and for want of room a device refuses only the start of a VM for which memory or disk is short (the licence limit of macOS VMs and the CPU answer for a VM that is no session VM stay as limits of the VM); an incomplete order and one that fails the checks against a dishonest hub are refused as such.
  - Status: offen
  - Where: [ADR-5880](../adr/5880-a-runner-device-manages-lima-vms-and-nothing-inside-them.md) (the boundary, the six ordered steps, the open points); the built state is in [KONZEPT part D](../KONZEPT.md#d-offen)

## R-P Assignment guardrails (`PROJECT.md`)

- ID: R-P.1
  - Requirement: The concept is implemented completely (all rows of this document).
  - Comp: all
  - Spec: 09
  - Tests: this matrix; M3 acceptance
- ID: R-P.2
  - Requirement: New packages in the existing repos, consistent with the code base, reuse of proven building blocks, legacy code untouched.
  - Comp: all
  - Spec: 00 §5, §7
  - Tests: CON-04, U-HUB-legacy-untouched, U-RUN-legacy-untouched
- ID: R-P.3
  - Requirement: 100 % line and branch coverage for all new code, technically enforced.
  - Comp: all
  - Spec: 07 §3
  - Tests: coverage gates in `make platform-ci` and CI
- ID: R-P.4
  - Requirement: Every requirement has at least one E2E test.
  - Comp: E2E
  - Spec: 01 §coverage check
  - Tests: traceability test `e2e/platform/test_traceability.py`
- ID: R-P.5
  - Requirement: Hermetic main suite: real Claude Code against the model double, GitHub and mail doubles, passkey via virtual authenticator, real Lima VMs.
  - Comp: E2E, DBL
  - Spec: 07 §5
  - Tests: E2E-01..E2E-11, E2E-13..E2E-40 (network egress check)
- ID: R-P.6
  - Requirement: A few live tests (OpenRouter/DeepSeek, GitHub test repository, subscription read-only).
  - Comp: E2E
  - Spec: 07 §6
  - Tests: LIVE-01..LIVE-04
- ID: R-P.7
  - Requirement: Topologies T1 (single device) and T2 (hub on second device, runner on runner device).
  - Comp: E2E
  - Spec: 07 §5
  - Tests: E2E-32, all E2E marked "both"
- ID: R-P.8
  - Requirement: Everything built and tested on localhost / work devices; no production deployment, no tunnel changes.
  - Comp: E2E
  - Spec: 07 §7
  - Tests: E2E-32 (asserts no non-LAN egress)
- ID: R-P.9
  - Requirement: Public-repo hygiene: no internal host names, IPs or secrets in code, docs, fixtures or commits.
  - Comp: all
  - Spec: 00
  - Tests: U-HUB-hygiene, U-RUN-hygiene (repository scan test)
- ID: R-P.10
  - Requirement: Existing Claude subscription profiles are never modified, logged out, re-logged or refreshed; only the current access token may be read.
  - Comp: E2E
  - Spec: 07 §6
  - Tests: LIVE-03 (asserts profile files unchanged)
- ID: R-P.11
  - Requirement: Work on integration branches with draft PRs; no merge into `develop`, no force push.
  - Comp: all
  - Spec: 00 §6
  - Tests: M3 acceptance (branch protection check)
- ID: R-P.12
  - Requirement: Platform devices and the platform model budget only for entitled orgs (private orgs from a platform invitation, operator-granted `org_platform_access`, or – while the root-signed switch `open_platform_access` is on – every org without an explicit entry, ADR-079).
  - Comp: HUB, WEB
  - Spec: ADR-026, ADR-079, 03 §4.3
  - Tests: E2E-01 (private org gets platform device), E2E-05 (non-private org refused with `platform_access_denied` until granted)
- ID: R-P.13
  - Requirement: Platform model budget per org and day (`PLATFORM_BUDGET_USD_PER_ORG_DAY`, `budget_exceeded`).
  - Comp: HUB, RUN
  - Spec: 03 §2, §9, 05 §10
  - Tests: E2E-27 (budget step)
- ID: R-P.14
  - Requirement: Usage billing with prepaid credit (concept ideas 45–47): DFX tokens and DFX VM runtime charged by a versioned price list, credit per organization set by the operator, no new paid start and paused sessions while the credit is used up, continuation after a credit; own resources free.
  - Comp: HUB, RUN, WEB
  - Spec: ADR-062, 12-billing.md
  - Tests: E2E-46

## Coverage check

| Section | Requirements |
|---|---|
| R-0 | 5 |
| R-1 | 13 |
| R-2 | 10 |
| R-3 | 13 |
| R-4 | 8 |
| R-5 | 6 |
| R-6 | 12 |
| R-7 | 8 |
| R-8 | 9 |
| R-9 | 7 |
| R-10 | 12 |
| R-11 | 9 |
| R-12 | 10 |
| R-13 | 8 |
| R-14 | 7 |
| R-15 | 3 |
| R-P | 13 |
| **Total** | **153** (130 from Grundprinzip and §1–§12 and idea 26); R-16 (24 rows) and R-E (38 rows) are tracked separately |

Every row of R-0 to R-13 names at least one `E2E-*` test; R-14, R-15 and R-P rows name the test or gate that
proves the decision.
Every milestone of `09-milestones.md` lists the R-IDs that must be green at its exit; the
traceability test checks this per milestone.
The file `e2e/platform/traceability.json` mirrors this matrix (ID → test IDs); the test
`test_traceability.py` fails if a requirement has no E2E test, if a referenced test ID does not exist in the
E2E suite, or if an E2E test references an unknown requirement ID.
