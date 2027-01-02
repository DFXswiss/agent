# agent.dfx.swiss – Implementation specification: 00 Overview

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#00-overview) (DOC-01).

Status: binding implementation specification, version 1 (2026-11-21).
Scope: the complete product described in `KONZEPT.md` §1–§13, with every open point of §14 decided
(see `docs/adr/`; numbers of the short concept version, mapped in [`KONZEPT.md`](../KONZEPT.md#teil-a--das-konzept)).
The concept in full (47 ideas) and the client's binding rules, which take precedence over this specification, are
[`docs/platform/KONZEPT.md`](../KONZEPT.md) – read it first.
Documents of this specification:

- File: `00-overview.md`
  - Content: this file: architecture, components, trust boundaries, technology, layout, branches, coexistence, glossary
- File: `01-requirements.md`
  - Content: traceability: every requirement with ID, owning component and tests
- File: `02-data-model.md`
  - Content: hub schema, runner store, guest journal, event format, migrations
- File: `03-api.md`
  - Content: hub API, live channels, device sync, guest control protocol, MCP platform API, operation types
- File: `04-crypto.md`
  - Content: key hierarchy, flows, formats, threat model
- File: `05-runner.md`
  - Content: VM management, sandbox, harness, hooks, session lifecycle, terminal recording, model access, subagents, pings
- File: `06-web.md`
  - Content: screens and flows of the web client
- File: `07-testing.md`
  - Content: test strategy, coverage gates, E2E, live tests, CI
- File: `08-monitoring.md`
  - Content: metrics device → VM → session, reuse of the existing monitoring stack, display
- File: `09-milestones.md`
  - Content: milestones and acceptance criteria
- File: `14-community.md`
  - Content: the community: one group chat of all users (data, API, crypto, web; KOR-26, ADR-069)
- File: `15-prerequisites.md`
  - Content: the register of every code a task can wait for or be refused for, with its justification and the step the platform starts (KOR-49, ADR-079)
- File: `16-ci-runners.md`
  - Content: concept, not built: self-hosted GitHub Actions jobs of the DFX organisations in throw-away Linux and macOS VMs – mechanics, trust classes, architecture, licences, hardware, operations, migration, open decisions (E-34, E-35, E-36)
- File: `17-dedicated-mac.md`
  - Content: dedicated Mac (ADR-325): a whole Mac mini of the device's stock ordered like a work VM, exclusive, steered over SSH without a platform key on the box, erased and verified before the next task, billed to the second
- File: `18-working-modes.md`
  - Content: working modes: the catalogue, choosing a mode (web, agent tool, a quoted sentence, passing on), the record, switching off and the frame of the drivers (ADR-098, KOR-75)
- File: `../adr/NNN-*.md`
  - Content: one decision per file

Not part of the specification: `docs/host-*.md` are workspace-internal operator notes required by `PROJECT.md`
(installations on the work devices).
They name concrete machines and are **never** copied into the repositories.

Normative words: **MUST**, **MUST NOT**, **SHOULD**, **MAY** as in RFC 2119.
Everything not marked as
an example is binding.
Where this specification and a spike prototype disagree, this specification
wins.
Where it is silent, the implementer follows the existing code base (`agent-core`, `agent`) and
records the decision in a new ADR before merging.

Devices are named by role only: **hub device** (runs the hub), **runner device** (an execution device
that runs Lima VMs), **second device** (a further machine used for two-device tests).
No document, test,
fixture or commit names internal host names, IP addresses or secrets.

---

## 1. Architecture in one picture

```
 Browser / phone (web client)                         Execution device (macOS, "runner device")
 ┌──────────────────────────────┐                     ┌──────────────────────────────────────────────────┐
 │ web/ (TS, React)             │                     │ agent-runner (host daemon, Python, launchd)      │
 │  core/: crypto, log verify,  │                     │  - device identity (Ed25519 + X25519)            │
 │   sync, protocol             │  HTTPS (signed)     │  - scope keys, membership-log verification       │
 │  ui/: screens                │◄──── SSE ──────────►│  - outbox (gapless) ⇄ hub, inbox cursors         │
 │ Passkey + PRF → identity     │                     │  - scheduler side: VM pool / clone / restart     │
 └──────────────┬───────────────┘                     │  - operation executor (GitHub REST, subagents)   │
                │ signed requests                     │  - credential vault (decrypt in memory only)     │
                ▼                                     │  - metrics sampler → hub + textfile collector    │
 ┌──────────────────────────────┐   WebSocket(hints)  │  - local PostgreSQL (own cluster)                │
 │ Hub (agent-core: agent_hub)  │◄───────────────────►│       │ HTTP over Lima-forwarded unix socket     │
 │ FastAPI + PostgreSQL         │   HTTPS (signed)    │       ▼                                          │
 │ - ciphertext store, metadata │                     │  Lima VM (one per workgroup and device)          │
 │ - membership log, rights     │                     │   agent-guest (system user `platform`)           │
 │ - tasks/sessions/ops state   │                     │    /mcp  (platform API for sessions)             │
 │ - dedupe on opaque tags      │                     │    /hooks/<Event> (policy, logging)              │
 │ - scheduler (device choice)  │                     │    /model/… (model gateway, credential inject)   │
 │ - audit + read log           │                     │    journal (SQLite, append-only)                 │
 │ - fan-out (LISTEN/NOTIFY)    │                     │    tmux + asciicast recorder                     │
 │ - serves web/ build          │                     │   session sandboxes (one UID + systemd unit +    │
 └──────────────────────────────┘                     │    Landlock each) running Claude Code (TUI)      │
                                                      └──────────────────────────────────────────────────┘
 Outside services: model providers (OpenRouter, Anthropic), GitHub (App, REST), mailbox (IMAP) – reached
 only from the execution device. The hub never talks to them on behalf of content - with one exception: the
 log store of the production logs, which the hub queries itself with its own read login (loki.query, ADR-775),
 and GitHub for the pull requests of the core repositories, which the hub reads itself with a read-only
 GitHub App (ADR-1137, rule E-83), and with it whether a named linked pull request of any repository its
 installation reaches ended (ADR-1316 D-2).
```

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) (rule [E-62](../KONZEPT.md#e-62)): the credential vault,
> the operations with a credential, the model credential injection and every call to an outside service with a
> credential move from the runner device of the platform to the central executor, a principal of the platform on a
> host it operates; the runner device keeps the VMs and carries sealed data only.
> The picture, the RUN row of §2 and
> the boundaries B4 and B6 of §3 describe the state built today; the remaining deviation is in
> [KONZEPT part D](../KONZEPT.md#d-offen).
> Devices of an organization: ADR-538 §6, D-538-1.

## 2. Components

- ID: HUB
  - Component: Hub
  - Repo / path: `agent-core`: `src/agent_hub/`
  - Runs on: hub device
  - Responsibility: Authentication (passkey session keys, device keys), membership-log enforcement, rights, ciphertext storage, plaintext metadata (tasks, sessions, operations, metrics), deterministic duplicate detection on opaque tags, device scheduling, live fan-out, audit and read log, serving the web build.
    Never sees confidential content, except the parameters and the relayed result of a `loki.query` (ADR-775, §3) and the pull requests of the core repositories, which it reads itself with a read-only GitHub App and keeps in the clear (ADR-1137, rule E-83, §3), and the repository, number and state of a named linked pull request of any repository its installation reaches (ADR-1316 D-2, §3).
- ID: WEB
  - Component: Web client
  - Repo / path: `agent-core`: `web/`
  - Runs on: browser
  - Responsibility: All user flows; encryption and decryption of user content; identity bundle, PRF, recovery; membership-log verification; key wrapping and rotation; countdown and live views.
- ID: RUN
  - Component: Runner (host daemon)
  - Repo / path: `agent`: `src/agent_runner/`
  - Runs on: runner device (macOS)
  - Responsibility: Device enrollment and identity, scope keys, outbox/inbox sync with resume, VM lifecycle (golden image, pool, clone, stop, delete), session start/stop, prompt delivery, operation validation and execution (GitHub, subagents, task title), credential handling, model-gateway credential provisioning, metrics.
- ID: GST
  - Component: Guest agent
  - Repo / path: `agent`: `src/agent_guest/` (stdlib only; the boot key's module is the stated exception, section 4)
  - Runs on: inside each Lima VM
  - Responsibility: Session sandboxes, MCP platform API, HTTP hooks with deterministic policy, model gateway, prompt-origin check, transcript and terminal capture, append-only journal, control endpoint for RUN.
- ID: SBX
  - Component: Sandbox profile
  - Repo / path: `agent`: `images/` + `src/agent_guest/sandbox/`
  - Runs on: inside each Lima VM
  - Responsibility: Golden image definition, managed Claude Code settings, harness text, Landlock launcher, systemd unit properties, nftables rules, mounts.
- ID: DBL
  - Component: Test doubles
  - Repo / path: `agent`: `src/agent_doubles/` (stdlib only)
  - Runs on: test machines
  - Responsibility: Model double (Anthropic Messages API), GitHub double (REST + device flow + Git Data API), mail double (SMTP in, IMAP out), login-CLI double.
- ID: GMR
  - Component: Git mirror ([ADR-4717](../adr/4717-a-git-mirror-in-the-local-network-serves-reads.md), [ADR-5951](../adr/5951-the-git-data-of-a-session-lies-in-the-git-mirror.md))
  - Repo / path: `agent`: `src/agent_gitmirror/` (standard library, `cryptography` and the `git` program)
  - Runs on: a VM of its own in the local network of the runner devices
  - Responsibility: Serves whole commits of the covered repositories by their SHA to the platform's runner devices, which verify every object; follows GitHub, which stays the only source of what is on GitHub.
    Keeps the commits of a session that are not pushed yet, apart from the mirrored repositories, and gives them to that session alone.
- ID: E2E
  - Component: End-to-end suite
  - Repo / path: `agent-core`: `e2e/platform/`
  - Runs on: test machines
  - Responsibility: Orchestrates hub, runner, VMs, doubles and Playwright across topologies T1 and T2.
- ID: MON
  - Component: Monitoring assets
  - Repo / path: `agent`: `deploy/monitoring/`
  - Runs on: runner device / monitoring hub
  - Responsibility: Textfile collector output of RUN, launchd plist, Grafana dashboard JSON and alert rules prepared as patch for the infrastructure repository.
- ID: CON
  - Component: Contracts
  - Repo / path: `agent-core`: `contracts/` (copied to `agent`: `contracts/`)
  - Runs on: both
  - Responsibility: JSON Schemas of every message in `03-api.md`, crypto test vectors, golden fixtures.
    Single source of truth for cross-component formats.

## 3. Trust boundaries

- Boundary: B1 Browser ↔ Hub
  - Trusted side: browser (after passkey + identity unlock)
  - Untrusted side: hub
  - Enforced by: E2E encryption (`04-crypto.md`), client-side membership-log verification, signed events.
    The hub can withhold or delay data but cannot read, forge or inject.
- Boundary: B2 Runner ↔ Hub
  - Trusted side: runner (device keys)
  - Untrusted side: hub
  - Enforced by: same as B1; runner verifies the membership log and every author signature before acting on an event (prompt, setting, assignment).
- Boundary: B3 Hub ↔ Internet
  - Trusted side: hub
  - Untrusted side: everybody
  - Enforced by: signed requests, passkey ceremonies, rate limits, input limits, strict CSP.
- Boundary: B4 Runner host ↔ VM
  - Trusted side: runner host
  - Untrusted side: VM (guest agent and sessions)
  - Enforced by: Only the host initiates connections (Lima-forwarded unix socket); the guest never holds device keys or scope keys; it receives exactly the plaintext of its own workgroup that it needs.
    Target of ADR-538 §4a (E-62, step P7): the runner no longer reads that plaintext; the guest holds in memory, for the current boot, the session keys of its own sessions that the central executor seals to its boot key, never a workgroup or organization key.
- Boundary: B5 Guest agent ↔ session sandbox
  - Trusted side: guest agent (`platform` user)
  - Untrusted side: Claude Code session
  - Enforced by: Two independent layers (`05-runner.md` §4): Claude Code managed settings + HTTP hooks, and OS sandbox (UID, systemd, Landlock, noexec, nftables).
    Sessions reach only `127.0.0.1:7700`.
- Boundary: B6 Execution device ↔ outside services
  - Trusted side: execution device
  - Untrusted side: model providers, GitHub, mailbox
  - Enforced by: TLS, per-credential scoping (GitHub App, OpenRouter guardrail), formal operation checks.
    Target of ADR-538 (E-62): the central executor, not the runner device of the platform, is this boundary's inner side (note in §1).
    Exception ([ADR-775](../adr/775-production-logs-through-the-hub.md)): towards the log store of the production logs the hub is the inner side, with its own read login, Basic authentication over TLS and no other path than `query_range`.
    Second exception ([ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), rule [E-83](../KONZEPT.md#e-83)): towards GitHub the hub is the inner side for reading the pull requests of the core repositories, with a read-only GitHub App of its own and GraphQL reads only.
    Third exception ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) D-2): with the same installation the hub also reads whether a named linked pull request of any repository the installation reaches ended, and keeps that repository's name, the number and the state (`hub.pr_link_pull`).
    It also keeps the names of the repositories the installation reaches (`hub.installation_reach`, [04 §7](04-crypto.md#7-what-the-hub-sees-in-plaintext-exhaustive)).
    Since the owner's decision of 2026-12-19 ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)) the single-App work replaces that App by "DFX Agent" with read-only tokens; no new reader App is created.
- Boundary: B7 Agent tool ↔ Hub (ADR-056, `11-agent-access.md`)
  - Trusted side: agent tool `agent-platform` on the user's computer: a trusted client of the user (holds the user's identity, decrypts, verifies like a browser)
  - Untrusted side: hub
  - Enforced by: as B1: the tool verifies logs, wraps and the platform log itself and pins the hub key at pairing (`11-agent-access.md` §8.3); the identity reaches it only sealed with a secret the hub never sees.
    The user trusts the agent like an unlocked browser of their own: it can do everything the user can.

KONZEPT §5 trust statement made concrete: the user trusts the **execution device** that serves their
workgroup with plaintext; the user does **not** trust the hub with any confidential content.
Confidential
= prompts, answers, tool inputs/outputs, terminal bytes, file changes, whiteboard content, task titles and
descriptions, names of organizations/workgroups/members/devices, operation parameters and results,
credentials.
Hub-visible metadata is listed exhaustively in `04-crypto.md` §7.
One exception
([ADR-775](../adr/775-production-logs-through-the-hub.md)): the hub sees the parameters of a `loki.query` (the LogQL
text, time range, limit, direction) and stores them in its record of log queries, and it holds the query's result in
the memory of the request that relays it, never stored.
A second exception ([ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), rule [E-83](../KONZEPT.md#e-83)): the hub reads the pull requests of the core repositories of `docs/a38.md` itself and keeps their names, titles, authors, branches, states and checks in the clear (`04-crypto.md` §7); their texts it never stores.
A third exception ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) D-2): for a named linked pull request of any repository its installation reaches the hub keeps the repository, number and state in the clear (`hub.pr_link_pull`) and reads whether it ended; it also keeps the names of the repositories the installation reaches (`hub.installation_reach`).

### 3.1 Where each check happens (binding)

| Check | HUB | RUN | GST | WEB |
|---|---|---|---|---|
| Authentication of browsers (passkey, session key) and devices (Ed25519) | ✔ | – | – | – |
| Authentication of sessions (session token) | – | – | ✔ | – |
| Rights (org role, wg access, device assignment) from the membership log | ✔ enforcing | ✔ verifying (refuses to act on events from non-writers) | – | ✔ verifying (UI and refusal on read) |
| Event header schema, author signature, kind allowed for author kind, epoch current, size | ✔ | ✔ | – | ✔ |
| Tool policy (PreToolUse), prompt origin (UserPromptSubmit) | – | – | ✔ | – |
| MCP argument schema (syntactic) | – | ✔ (again) | ✔ | – |
| Operation formal checks on plaintext parameters (repo allow-list, branch rules, paths, sizes, secret patterns) | ✔ only for `loki.query`, again (ADR-775, `agent_hub.loki.params`) | ✔ | – | – |
| Operation rights (actor is writer, type allowed, limits such as subagent depth/count) | ✔ | ✔ (pre-check) | – | – |
| Duplicate detection | ✔ on opaque dedupe tag (authoritative, cross-device) | computes tag | – | – |
| Execution of GitHub operations with the user's token | – | ✔ (host, REST and Git over HTTPS) | – | – |
| Start of subagent sessions | decides (limits) | ✔ starts | ✔ creates sandbox | – |
| Encryption / decryption | – | ✔ | – | ✔ |

## 4. Technology decisions (with reasons)

- Topic: Hub language/framework
  - Decision: Python ≥ 3.12, FastAPI, uvicorn, psycopg 3 (+ `psycopg_pool`), `cryptography` ≥ 50
  - Reason: Same stack as `agent-core`; reuse of `agent_core.signing`, `agent_core.passkey`, record migration patterns. 3.12 is the CI version of both repos and the guest OS version.
- Topic: Hub database
  - Decision: PostgreSQL ≥ 16, one database, schema `hub`, owner/writer roles, append-only triggers
  - Reason: Same pattern as the Team Record (`record/migrate.py`); drops the SQLite part of the legacy hub; enables multiple hub processes via `LISTEN/NOTIFY`.
- Topic: Hub live channels
  - Decision: Browser: server-sent events read with `fetch` streaming (signed request headers).
    Device: WebSocket carrying **hints only**; all data moves by signed HTTP pull/push
  - Reason: Same transport split as the legacy hub; "push is a hint, pull is the truth" makes reconnect trivial (`03-api.md` §6).
- Topic: Web
  - Decision: TypeScript (strict), Vite, React 18, Tailwind 3, `@xterm/xterm` for the terminal view; crypto/protocol core framework-free in `web/src/core/`
  - Reason: Spike D recommendation; consistent with the DFX `app` repo; Vitest + Playwright give a merged 100 % gate.
- Topic: Web crypto
  - Decision: WebCrypto only (X25519, Ed25519, HKDF, AES-GCM, P-256); no JS crypto dependency except OPAQUE through `@serenity-kit/opaque` (ADR-563 §11.1, `04-crypto.md` §1)
  - Reason: Proven byte-identical with pyca `cryptography` in Spike D.
- Topic: Runner
  - Decision: Python ≥ 3.12, asyncio, httpx, websockets, psycopg 3, `cryptography`; LaunchDaemon on macOS
  - Reason: Same stack as `agent`; reuse of `pg.py` patterns, key file handling, mailbox polling, usage parsing.
- Topic: Runner store
  - Decision: Own local PostgreSQL cluster under `$AGENT_RUNNER_HOME/pg`
  - Reason: Same as `agent`; separate from any existing `agent` installation.
- Topic: Guest agent
  - Decision: Python 3.12 **standard library only** (`http.server`, `sqlite3`, `ctypes`); installed into the golden image.
    One stated exception ([ADR-538](../adr/538-a-runner-is-only-hardware.md) §3, step P3; [key model](../key-model.md) KM-37): the control process loads the pinned pyca `cryptography` wheel for its boot key (`agent_guest/bootkey.py`, `05-runner.md` §5.1)
  - Reason: Boot speed, no package manager in the hot path, small audit surface; Spike B prototype is stdlib.
    X25519 and HPKE are not in the standard library.
- Topic: VMs
  - Decision: Lima ≥ 2.3, `vmType: vz`, Ubuntu 24.04 arm64, golden image + warm pool
  - Reason: Spike A: 0.1 s pool assignment, ≤ 6.0 s clone fallback.
- Topic: Session sandbox
  - Decision: per-session UID, transient systemd unit with hardening, Landlock launcher (Python, stdlib `ctypes`), noexec mounts, nftables per UID, Claude Code managed settings + `--restricted` + HTTP hooks
  - Reason: Spike B: each layer alone stopped all 27 scripted and 42 model-driven attacks.
- Topic: Agent software
  - Decision: Claude Code, pinned version (baseline 2.1.330), interactive TUI in tmux
  - Reason: KONZEPT §4/§6 (native terminal view); auto-update disabled; upgrades pass the gate of `runbooks/claude-code-upgrade-gate.md`.
- Topic: Model access
  - Decision: OpenRouter default `deepseek/deepseek-v4.1-flash-1017`; Anthropic API key; Claude subscription token; all through the guest model gateway
  - Reason: Spike C compatibility matrix; credentials never enter the sandbox.
- Topic: GitHub
  - Decision: GitHub App, user-to-server tokens obtained by device flow on the execution device; REST and Git Data API only; no `git` binary
  - Reason: Least privilege, no token at the hub, no execution of untrusted repository content.
- Topic: Monitoring
  - Decision: Prometheus text format via node_exporter textfile collector on the runner device + samples to the hub for the web UI; Grafana dashboards and alert rules as files
  - Reason: Reuses the infrastructure repository conventions (Alloy push, textfile, provisioning).
- Topic: Tests
  - Decision: pytest + coverage (branch) 100 %, Vitest + Playwright + monocart merged 100 %, real PostgreSQL, real Lima, real Claude Code against doubles
  - Reason: `PROJECT.md`; patterns from both repos and Spikes C/D.

## 5. Repository layout

**Amendment (INF-06, [ADR-061](../adr/061-one-repository.md)):** the two repositories are one, `DFXswiss/agent`;
agent-core was merged into it with its history and **every path below stays as it is** (5.1 and 5.2 now describe the
parts by their former repository).
There is one `contracts/` (no copy, no synchronisation) and one `docs/platform/`.
The import rule below ("within the same repository") reads: the hub may import the listed `agent_core` modules, the
runner the listed `agent_cli` modules, and the hub, the runner (with the agent tool), the guest and the doubles do not
import each other (`tests/platform/test_import_boundaries.py`).
One distribution `dfx-agent` with the extras
`platform` (runner, agent tool) and `hub` (hub image) replaces the two (ADR-061 §2).

### 5.1 `agent-core` (hub, web, contracts, E2E)

```
src/agent_hub/                 new hub package (no import from agent_core.app, db, teams, tokens, github)
  __init__.py  __main__.py     `python -m agent_hub` / console script `agent-hub`
  config.py                    fail-closed env loading (prefix AGENT_HUB_)
  app.py                       FastAPI factory, middleware (signature gate, CSP, limits)
  auth/                        passkey ceremonies, session certificates, device auth, request gate
  crypto/                      reference crypto implementation (used by the vector generator and for verification)
  log/                         membership-log + platform-log verification and projection
  events/                      event validation, storage, cursors, fan-out
  tasks/ sessions/ operations/ scheduler/ whiteboards/ notifications/ credentials/ requests/
  monitoring/                  metric ingestion, rollups, queries
  audit/                       append-only audit + read log, checkpoints
  stream/                      SSE (browser) and WebSocket (device) endpoints
  db/                          migrations (SQL files), pool, migrate CLI
  static/                      built web assets (generated by `npm run build`, git-ignored except .keep)
web/                           Vite project (package.json, src/core, src/ui, tests, e2e unit)
contracts/                     JSON Schemas, enums/ (closed lists), vectors/, tools/make_vectors.py
native/                        the repository's own native parts: opaque/ (PyO3/maturin binding of opaque-ke,
                               04-crypto.md section 1; built with `make native-opaque`, Rust 1.85 or later);
                               macos-menu-bar/ (the macOS menu bar app, Swift, ADR-4509; `make menu-bar-app` on a Mac)
e2e/platform/                  cross-repo E2E: orchestrator (Python), Playwright specs (TS)
docs/platform/                 README.md (entry), PLATFORM-DESIGN.md, spec/ + adr/ (same in both repos), decisions/,
                               acceptance/, runbooks/, manual-checks/, spec-deviations.md
tests/platform/                pytest suite for agent_hub (separate from legacy tests/)
```

### 5.2 `agent` (runner, guest, doubles, images)

```
src/agent_runner/              host daemon and CLI `agent-runner`
  config.py identity.py keys.py store/ (PostgreSQL) sync/ (outbox, inbox, ws) crypto/ (mirror of web core)
  vm/ (lima, golden, pool) guestlink/ (control client) sessions/ operations/ github/ credentials/
  model/ (credential selection, quota polling) login/ (setup-token relay, mailbox automation)
  metrics/ service/ (launchd) cli.py
src/agent_guest/               in-VM agent, stdlib only (bootkey.py: pinned cryptography, section 4)
  server.py (127.0.0.1:7700: /mcp /hooks /model) control.py (unix socket API) journal.py policy.py
  mcp.py gateway.py sessions.py sandbox/ (landlock.py, unit.py) recorder.py transcript.py
src/agent_doubles/             model/, github/, mail/, login_cli/ (stdlib only)
src/agent_gitmirror/           the Git mirror of the local network, a service in a VM of its own (ADR-4717)
images/                        golden.yaml, provision scripts, managed-settings template, harness text, nftables
deploy/monitoring/             dashboards, alert rules, launchd plist template for the textfile writer
contracts/                     copy of agent-core/contracts (checked by hash, see 07-testing.md)
tests/platform/                pytest suites for agent_runner, agent_guest, agent_doubles
docs/platform/                 same layout as in agent-core (spec/ and adr/ identical); runner decisions and acceptance
```

Rules for both repos:
- New code MUST NOT modify legacy modules.
  It MAY import the following legacy modules read-only, **within the
  same repository** (`agent` cannot import `agent_core` and vice versa).
  In `agent-core`: `agent_core.signing` (pure helpers: `request_text`, `response_text`, `b64url_encode/decode`, `parse_time`,
  `format_time`, `sha256_hex`, `ed25519_public_key_valid`, `p256_public_key_valid`, `HubSigner`),
  `agent_core.passkey.{errors,encoding,webauthn,certificate,relying_party}`,
  `agent_core.record.{connection,checkpoint}` and the helpers `event.record_hash`, `event.next_received_at`;
  `HubSigner` requires a key ID matching `[a-z0-9-]`.
  In `agent`: `agent_cli.pg` (cluster management),
  `agent_cli.keys.request_text`/`response_text` (the client-side `agent-request-v1` texts) and
  `agent_cli.account_login` (its `Mailbox` value, which the runner builds from the decrypted `mailbox` credential –
  `load_mailbox` is not used – and its message helpers, read by the runner's own sign-in mail reader; the legacy
  `newest_magic_link` is not called by the runner), and
  `agent_cli.a38_review.check_comment` with `agent_cli.a38_errors` (the A38 guard's own verdict on one review
  comment, behind `github.comment` `a38_review`, FIX-02: a copy would drift from the guard it must agree with;
  `check_comment` is part of the guard and maintained with it), with `looks_like_review` and
  `mixes_report_and_review` of the same module and `agent_cli.local_ci.parse_comment` (the existing parser of the local
  CI report block) behind the comment gate (ADR-382: the gate classifies a comment the way the guard does), and
  `agent_cli.a38_guard` (`fetch_pull`, `resolve_trusted_guard_config`, `collect_comments`, `assess_pull` read only
  with `dry_run`, `ATTRIBUTION_PATTERNS_ENV`), `agent_cli.a38_review.evaluate_review_gate`,
  `agent_cli.pr_guard_config.one_review_for` and `agent_cli.readme_only.pull_markdown_and_guard_docs` behind the
  approval gate (ADR-871 section 7: the gate takes over the guard's judgment of a pull request, so it runs the guard's
  own code instead of a copy that would drift from it).
  The usage
  parsers of
  `agent_cli.usage` (`windows_snapshot`, `spend_snapshot`) are **copied and adapted** (they depend on
  `drivers.json` specs and the legacy store); the copy maps the windows explicitly: `five_hour` → `five_hour`,
  `weekly`/`seven_day` → `seven_day`, per-model weekly → `weekly:<model>`.
  `_parse_login_credentials` is not
  used.
  Any other reuse is by copying into the new package (and then counts as new code under the 100 % gate).
- If a legacy function needed by the new code is not importable without side effects, it is copied and the
  copy names its origin in the module docstring.

## 6. Integration branches and work-package branches

**Amendment (INF-06, ADR-061):** one repository, integration branch `ad5f2026-live` of `DFXswiss/agent`
(PROJECT.md decision 12); the table below is history.

| Repo | Integration branch | Base |
|---|---|---|
| `agent-core` | `ad5f2026-agent-platform` | `develop` |
| `agent` | `ad5f2026-agent-platform` | `develop` |

- **Superseded by ADR-027 §1:** work packages branch off the integration branch as `ad5f2026-<package id>` and land
  by a serial fast-forward merge (`tools/wp/merge.sh`) without per-package PRs; the milestone acceptance packages
  open one draft PR per repository from the integration branch to `develop`.
  Original rule: work packages branch
  off the integration branch as `<8-hex id>-<slug>` (repo convention) and open draft PRs **against the integration
  branch**.
  PR titles: `<8-hex id> - <sentence>`; PR text `EN:` summary of at
  most four sentences (agent repo additionally `DE:`), "Reused/Added" list with file:line (agent `REVIEW.md`).
- Integration branches are merged back into `develop` only by a human at cutover (not part of this work).
- `develop` is merged into the integration branch at the start of each milestone (no rebase, no force push).
- Commits: one English sentence ending with a period, signed.

## 7. Coexistence with the legacy code

- Aspect: Process
  - Legacy: `python -m agent_core` (port 8787)
  - New: `python -m agent_hub` (default port 8788)
- Aspect: Env prefix
  - Legacy: `AGENT_CORE_*`
  - New: `AGENT_HUB_*` (hub), `AGENT_RUNNER_*` (runner), `AGENT_GUEST_*` (guest)
- Aspect: Database
  - Legacy: SQLite + PostgreSQL schema `record`
  - New: PostgreSQL database `agent_hub`, schema `hub`; never shares a database with the record
- Aspect: URL space
  - Legacy: `/api/…`, `/sync/…`, `/auth/…`, `/pair…`, `/health`
  - New: `/v1/…` for API and streams, `/` and `/assets/…` for the web client, `/v1/health`
- Aspect: Runner home
  - Legacy: `~/.local/share/agent`
  - New: `~/.local/share/agent-runner` (`AGENT_RUNNER_HOME`)
- Aspect: launchd label
  - Legacy: `swiss.dfx.agent` (LaunchAgent)
  - New: `swiss.dfx.agent-runner` (LaunchDaemon with `UserName`)
- Aspect: Tests
  - Legacy: `tests/`
  - New: `tests/platform/`, separate coverage configuration (`07-testing.md` §3)
- Aspect: CI
  - Legacy: existing workflows unchanged
  - New: new workflow files `platform-*.yml`
- Aspect: Docs
  - Legacy: `DESIGN.md`, `*-PROTOCOL.md` unchanged
  - New: `docs/platform/README.md` is the entry; `docs/platform/PLATFORM-DESIGN.md` states that, for the platform packages, this specification and its ADRs replace DESIGN.md §20, §24, §25 and the other sections listed in ADR-001

Cutover (not part of this work, documented in `09-milestones.md` M4 as a plan only): new hub behind the
production name, legacy hub retired, legacy runner untouched on developer machines.
No data migration:
the new platform starts empty; the legacy Team Record remains readable from its own database.

## 8. Main flows (summary; details in the referenced documents)

1. **Invitation and first login** (`04-crypto.md` §5.1–5.3, `06-web.md` §3): code → passkey with PRF →
   identity bundle (PRF required; recovery code on request, ADR-055) → accept → private organization (genesis) with default workgroup, or join
   the organization named in the invitation.
   Superseded by ADR-563 (rule E-55; built by AUTH-04 … AUTH-06): code →
   a sign-in method of the user's choice (passkey with PRF, passkey with a passphrase, email and password, or key
   file) → the same identity bundle with one slot for that method → accept or genesis.
2. **First task** (`03-api.md` §4.6, `05-runner.md` §6, `06-web.md` §4): prompt → browser encrypts, ensures a
   device is assigned to the workgroup (auto-assigns a platform device for private organizations) → hub
   creates task + session, picks the device, sends a hint → runner assigns a pool VM, starts the sandboxed
   Claude Code, delivers the prompt → status transitions stream to the countdown → answers stream to chat.
   Target: `session.working` ≤ 10 s after the hub accepted the task.
3. **Operation** (`03-api.md` §8–9): session calls `request_operation` → guest checks syntax → runner checks
   formally, computes dedupe tag → hub checks rights/limits/duplicates and records → runner executes →
   result encrypted to hub and back to the session.
4. **Whiteboard entry with notification** (`03-api.md` §4.9, `05-runner.md` §9): browser encrypts entry →
   hub stores, creates content-free notifications → runner receives a content-free ping → guest attaches a
   content-free notice to the next hook answer of each active session in scope.

## 9. Glossary

- Term: Organization (org)
  - Meaning: Top level of the hierarchy.
    Has members (admin or member), workgroups, devices, an org whiteboard and an org key.
- Term: Private organization
  - Meaning: Organization created automatically for a user whose invitation names no organization.
- Term: Workgroup (wg)
  - Meaning: Second level.
    Has members with read or write access, assigned devices, a wg whiteboard and a wg key.
    Every org has exactly one **default workgroup**, in which every org member has write access.
- Term: Task
  - Meaning: Third level.
    Created for every user request; has an ID, an encrypted short description (title), an owner, a state and one main session plus subagent sessions.
    No project level exists.
- Term: Session
  - Meaning: One Claude Code process in one sandbox in the workgroup VM on one device.
    Main session of a task or subagent session.
- Term: Subagent session
  - Meaning: Session started by the platform after an accepted `subagent.request` operation; linked to the same task and to the requesting (parent) session.
- Term: Hub
  - Meaning: `agent_hub`, central coordinator.
    Zero knowledge of confidential content, except the parameters and the relayed result of a `loki.query` ([ADR-775](../adr/775-production-logs-through-the-hub.md); see §3) and the pull requests of the core repositories ([ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md); see §3).
    Also the repository, number and state of a named linked pull request ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) D-2; see §3).
- Term: Runner / runner device
  - Meaning: Execution device with `agent-runner`.
    **Platform device**: provided by DFX and certified in the platform log.
    **Org device**: owned by an organization, enrolled with an org device invitation.
- Term: Guest agent
  - Meaning: `agent-guest` inside a VM.
- Term: Golden image
  - Meaning: Stopped, versioned Lima VM used as clone source.
- Term: Warm pool
  - Meaning: Running neutral clones of the golden image without workgroup data.
- Term: Membership log
  - Meaning: Per-organization signed, hash-chained, append-only log of membership, rights, device assignments and key epochs.
- Term: Platform log
  - Meaning: Platform-wide signed log of operator registrations, platform device certifications and platform roles.
- Term: Scope / scope key
  - Meaning: Encryption domain: `org` (org key OK), `wg` (workgroup key WK), `cred` (per-user credential key CK; per organization for company GitHub accounts, readable by its devices only, ADR-078).
    Keys have epochs.
- Term: Wrap
  - Meaning: HPKE encryption of a scope key for one recipient (user identity or device).
- Term: Identity bundle
  - Meaning: A user's private X25519 and Ed25519 keys, stored at the hub only encrypted (per passkey slot and recovery slot).
- Term: Recovery code
  - Meaning: 128-bit code, shown once when it is made (on request in the settings, after a recovery; ADR-055); unlocks the identity bundle without a passkey.
- Term: Invitation code
  - Meaning: 128-bit single-use code; the hub only sees a derived invitation ID.
- Term: Event
  - Meaning: Encrypted, signed record in one scope; ordered by the hub per scope (`scope_seq`).
- Term: Outbox
  - Meaning: Runner-side queue of events with gapless `origin_seq`, pushed with resume after interruption.
- Term: Operation
  - Meaning: A platform action requested by a session (`03-api.md` §9).
    Every request gets a hub record.
- Term: Dedupe tag
  - Meaning: HMAC over the canonical deduplication fields of an operation, keyed with a workgroup-key derivative; lets the hub detect duplicates without seeing parameters.
- Term: Idempotency key
  - Meaning: Optional caller-provided key that marks a repetition as the same request; it never replaces the derived dedupe fields of a type that has them (KOR-28).
- Term: Device request
  - Meaning: User-initiated request routed by the hub to one device (e.g. GitHub connect, Claude login), encrypted end to end.
- Term: Ping
  - Meaning: Content-free notice that something new is available.
- Term: Harness
  - Meaning: Fixed rules text plus generated context given to every session.
- Term: Hook
  - Meaning: Claude Code HTTP hook handled by the guest agent.
- Term: Model gateway
  - Meaning: Guest endpoint `/model/…` that injects the provider credential and records usage.
- Term: T1 / T2
  - Meaning: Test topologies: everything on the runner device / hub on the second device and runner on the runner device.
