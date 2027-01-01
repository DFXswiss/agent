# Runbook: local development and tests

Scope: setting up the checkout, the binding local gates and the E2E suite
([07 §1, §3, §5, §7](../spec/07-testing.md#3-coverage-gates), ADR-027 §6).
GitHub workflows `platform-*.yml`
run the same commands; when GitHub Actions are unavailable the local gates are binding.

## 1. Setup

One checkout of `DFXswiss/agent` (the former agent-core is part of it since ADR-061), on the integration branch or a
branch of it.

```bash
uv venv --python 3.12 .venv && . .venv/bin/activate
pip install -e ".[platform,hub,platform-test]"   # agent-hub, agent-runner, agent-guest, agent-platform, doubles
make native-opaque                               # the OPAQUE binding native/opaque; needs Rust 1.85 or later
cd web && npm ci && cd ..                        # Node version in web/.nvmrc
npm ci --prefix contracts                        # Ajv for the contract harness contracts/tools/validate.mjs
```

`make native-opaque` builds the repository's own OPAQUE binding with the Rust toolchain (1.85 or later, the
`rust-version` of `native/opaque/Cargo.toml`; for example through `rustup`) and installs it into the active
environment; without it the crypto tests of the hub and the runner copy fail on `import agent_opaque`, and so do
`make platform-test` and `make platform-ci`.
Run it again after a change below `native/opaque` (see
`native/opaque/README.md`).

Tests need a real PostgreSQL ≥ 16 (no mocks, never skipped):

- Tests: hub (`tests/platform/hub/`)
  - Variable: `AGENT_HUB_TEST_POSTGRES`
  - Content: superuser DSN of a disposable local cluster; each test database `t_hub_<hex>` with owner/writer roles is created by the fixture
- Tests: runner (`tests/platform/runner/`)
  - Variable: `AGENT_RUNNER_TEST_PG`
  - Content: DSN of a disposable cluster (else `initdb` per test session)

A run of the whole Playwright suite in one piece (`npm run test:e2e` without a project or a file) starts seven hubs of about 22 connections each, so its cluster needs `max_connections` of 200.
A run of single files or of one shard starts only the hubs it needs ([HOT-21](../decisions/HOT-21.md)); with at most four of them (about 88 connections) it stays below PostgreSQL's default of 100.
`performance.spec.ts` without `--no-deps` brings the whole suite, and with it all seven hubs.
Start a heavy run of the kind `playwright devices` in a test VM of 8 cores (16 GiB): on 4 cores the runs with three hubs used 6.5 to 7.6 GiB of the 7.7 GiB there.

For the hub tests a missing variable fails the suite (`pytest.fail`); the runner tests start their own cluster with `initdb` instead.
One cluster may serve both.
Use only loopback clusters you own.
A cluster that holds nothing but test databases runs the tests faster with the settings of `scripts/ci_postgres_throwaway.sql`: it never waits for the disk, which every dropped test database otherwise asks for.
Never use them for a cluster whose data you keep or for a measurement of response times.

## 2. Gates

- Command: `make platform-ci`
  - What it runs: `ruff check` + `ruff format --check` and the migration series check without a database (`scripts/check_migrations.py`), `mypy --strict`, pytest of hub, runner, guest, doubles, agent tool, probes library and monitoring helpers with **one** gate of 100 % lines and branches (`.coveragerc-platform`, combined with the Linux part), contract version tests and the derived-file guard,
    web gates (`npm run lint`, `typecheck`, `test:coverage` – Vitest, `src/core` and `src/ui` 100 % –, `test:e2e` – Playwright with the merged monocart gate over `src` 100 % (branches of `src/ui` from Vitest alone) –, `build:check`, `build` with the SRI/CSP check), E2E orchestrator lint/types/tests (100 %)
- Command: `make platform-ci-linux` (on the runner device)
  - What it runs: `scripts/guest-ci.sh`: the tests marked `linux` (Landlock, systemd units, nftables, guest services) as root in the Lima VM `<prefix>guest-ci`; copies `.coverage.linux.*` back for `coverage combine`
- Command: `make platform-test-hub`, `make platform-test-runner`
  - What it runs: short runs of one part, gated at 100 % for the files of that part
- Command: `make platform-web`, `make platform-e2e`
  - What it runs: the web gates and the E2E orchestrator gates alone
- Command: `make contracts-version`
  - What it runs: prints the contracts version computed from `contracts/` (never stored, see `contracts/README.md`)

The gates must be green before a change lands.
They bind fixed local ports: never run two gate runs at the same time
on one machine with the same port range.

Hygiene: `tests/platform/test_hygiene.py` rejects coverage pragmas, internal host names, private IP addresses, home
paths and token patterns in every platform path; `tests/platform/test_docs.py` checks every link and index of
`docs/platform/`.
Both repositories are public: name devices only by role (hub device, runner device, second device).

## 3. E2E (runner device)

```bash
e2e/platform/run.sh --topology t1 [--only E2E-06,E2E-08] [--repeat N] [--project desktop|mobile]
e2e/platform/run.sh --topology t2 --runner <ssh target of the runner device>   # hub on the second device
e2e/platform/run.sh --topology t1 --only PERF-01                               # time to working
e2e/platform/run.sh --topology t1 --live --only LIVE-01                        # live tests, owner accounts only
```

The orchestrator starts the hub, the doubles (model, GitHub, mail, login CLI) and runners with real Lima VMs from a
TEST_MODE golden (ADR-036), runs the Playwright specs `e2e/platform/specs/` with requirement tags and writes the
traceability report.
Prerequisites on the runner device: Lima, a golden image or the shared golden cache; runner
and doubles come from the same checkout (`AGENT_RUNNER_SRC` may name another).
Every Lima instance a run creates carries the run's prefix
(`AGENT_RUNNER_VM_PREFIX`); delete leftovers of your own prefix only.

Other suites on the runner device: the attack suite `scripts/run-atk.sh --prefix <prefix>` (for the acceptance run of a further agent program, [ADR-021](../adr/021-single-agent-software-v1.md), otherwise only when a person orders it,
[ADR-008](../adr/008-session-isolation-in-shared-vm.md#amendment-of-2026-12-22)), the monitoring test stack
([monitoring-patch-handover.md](monitoring-patch-handover.md)).

## 4. Web client from the working copy against the production hub

`npm run local` in `web/` runs the web client of your working copy against the real, unchanged hub
`https://agent.dfx.swiss`: only the frontend is local, every API call, stream and login goes to the hub.
The client
accepts no other origin than the hub's ([06 §10.4](../spec/06-web.md)) and passkeys are bound to the RP ID
`agent.dfx.swiss`, so the local client is served under that origin itself, inside a separate Chrome instance only.

Prerequisites: Node from `web/.nvmrc`, `npm ci` in `web/`, Google Chrome (or Chromium), `openssl` on the `PATH`.

```bash
cd web && npm run local                           # defaults: port 8443, opens Chrome
cd web && npm run local -- --port 9443 --no-open  # options go after --; CHROME_PATH names another Chrome binary
```

What it does:

- builds the client into `~/.agent-dfx-swiss-local/build/` with the production platform root key (taken from the
  hub's `GET /v1/config`, or from `VITE_PLATFORM_ROOT_KEY` when set) and rebuilds on every change of `web/`; the window
  reloads itself after each rebuild;
- serves that build over HTTPS (HTTP/2 like the hub, so the browser's own connection limit does not cap the tabs'
  event streams; the hub keeps at most 32 open streams per user, `03-api.md` section 5) on
  `127.0.0.1:8443` and forwards every other path (`/v1/…`, streams, WebSockets,
  `/agents.md`) unchanged to the hub, resolved through public DNS (one query to 1.1.1.1 of at most 2 s; where that is
  blocked, the system resolver for the rest of the run, whose answer is refused if it is this machine, so a hosts entry
  for the hub's name cannot make the server forward to itself); the page keeps the hub's own status and security
  headers (CSP), so it behaves like production;
- creates once a self-signed certificate for `agent.dfx.swiss` in `~/.agent-dfx-swiss-local/tls/`;
- opens Chrome with its own profile `~/.agent-dfx-swiss-local/chrome-profile/` (never your normal profile), where only
  `agent.dfx.swiss` resolves to the local server (`--host-resolver-rules`) and only that certificate is accepted
  (`--ignore-certificate-errors-spki-list` with its SPKI hash).
  Chrome then treats the page as secure, without a
  certificate error, which WebAuthn requires, so passkey login works.
  A trust-store entry (local CA) is not needed
  for that, so none is made: your normal browser, `/etc/hosts` and the system trust store stay unchanged.
  HTTP/3 and
  a system proxy are switched off in that instance only, because both would bypass the local server.

Passkeys: the profile is new, so it holds no passkeys of its own.
Sign in with a passkey of the platform authenticator
(iCloud Keychain on macOS), of a phone (QR code) or of a security key; a passkey saved only in the Google Password
Manager of your normal Chrome profile is not offered there.
The platform root key is read from the hub you are about to
use, so in this mode `platform_root_mismatch` cannot reveal a wrong hub; set `VITE_PLATFORM_ROOT_KEY` to the published
key ([platform-root-key.md](platform-root-key.md)) to keep that check.

The window shows a **LOCAL BUILD** badge; it exists only in this mode (the local server adds it, the build does not
contain it).
Every action in it is a real action on the production hub.

Stop: `Ctrl+C` in the terminal (ends the server and the Chrome instance).
Remove everything the tool created:
`rm -rf ~/.agent-dfx-swiss-local` (certificate, Chrome profile and local build; `AGENT_LOCAL_HOME` names another
directory).
Nothing else is stored: the certificate and the profile are throwaway, sign-ins live on the hub
(KONZEPT E-50).

## 5. Conventions

Commits: one English sentence ending with a period, signed.
New extension points are discovered, never added to
central lists (ADR-027 §4); schema migrations take the next free number, and in a series that
`.agent/migration-ids.json` names an ID from `python scripts/new_migration.py <series> <name> --purpose "<one line>"`
(ADR-504 §2; `--convert` and `--restamp` rename the branch's own, `--restamp <file>... --repair` repairs a duplicate
on develop, ADR-504 §7).
`tests/platform/migrations/` checks `released.txt` and replays the release histories of
both series against a fresh database (the order test, ADR-504 §4); it needs `AGENT_HUB_TEST_POSTGRES` (a TCP host)
like the hub suite, and `AGENT_RUNNER_TEST_PG` optionally like the runner suite (without it an ephemeral cluster is
started).
Contract changes are additive with a note
`contracts/changes/<id>.md`.
Decisions: `docs/platform/decisions/<id>.md`; architecture decisions: an ADR numbered by
the pull request that adds it (`docs/platform/adr/README.md`).
