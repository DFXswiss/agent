# Runbook: hub operation (process, database, limits, audit)

Scope: running `agent_hub` on the hub device ([03 §1–§2](../spec/03-api.md#2-configuration-of-the-hub-agent_hub_-fail-closed-like-agent_coreconfig),
[02 §6](../spec/02-data-model.md#6-migrations), ADR-002, ADR-003, ADR-019).
The legacy hub (`python -m agent_core`, port
8787) is independent and stays untouched ([00 §7](../spec/00-overview.md#7-coexistence-with-the-legacy-code)).
Deployment behind the production name is part of the cutover plan ([CUTOVER.md](../CUTOVER.md)), not of this runbook.

## 1. Operating rules

- **Exactly one hub process per database.**
  Rate limits, the recovery-attempt limit, the live streams (SSE to
  browsers, WebSocket to devices), reminders and the `metrics` frames are held in the process.
  A second process on
  the same database splits every limit and sends reminders and frames twice (AUD-01 D-03).
  Run `agent-hub serve`
  (one uvicorn worker, the default) under a supervisor that restarts it; never start workers or replicas.
  The mirror process of §3.1 is no hub process and may run beside it.
- The hub holds no secret content (zero knowledge, ADR-003), except the query text and, in memory only, the result of
  a `loki.query` (ADR-775), and the state of the core repositories' pull requests, which it reads itself and keeps in the clear (ADR-1137, rule E-83, §2.1).
  Its own secrets are the signing seed `AGENT_HUB_SIGNING_KEY`, the database credentials
  and, when production logs are set up, the read login at the log store (`AGENT_HUB_LOKI_PASSWORD`, with
  `AGENT_HUB_LOKI_URL` and `AGENT_HUB_LOKI_USER`) and, when the log store sits behind Cloudflare Access, its service
  token (`AGENT_HUB_LOKI_ACCESS_CLIENT_ID` and `AGENT_HUB_LOKI_ACCESS_CLIENT_SECRET`, both or neither, ADR-775 §2);
  and, when the reader of the core repositories is set up, the private key of its read-only GitHub App (`AGENT_HUB_GITHUB_APP_KEY`, §2.1, ADR-1137);
  keep them in the service's environment, never in files of the repository.
  The Loki password and the service token
  have no vault copy: the password is generated on the hub's host, and Cloudflare shows the token's secret only when
  it is created.
- The count of waiting subscriptions for the operators' monitor (`GET /v1/health/subscriptions`, 03-api.md §4.1)
  needs two settings, both or neither, else the hub does not start: `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` (the
  organization's ID) and `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256` (the SHA-256 of a dedicated read-only token, 64
  lower-case hex).
  Generate the token where the monitor's deployment secrets are kept (for example
  `openssl rand -base64 48`), give it only to that monitor's environment, and put only its hash into the hub's
  environment (`printf %s "$TOKEN" | sha256sum | cut -d' ' -f1`, only the 64 hex digits).
  The token is never written into a repository, a log or a chat; to
  rotate it, set a new hash and a new token together.
  Without the settings the route answers `404`, without the
  token every request `401`.
- **Keep the hub's clock right by slewing, and do not pause its host.**
  The hub says how old an admin's start past the review rule is, and the CI controller tells by it whether the pull request closed after the start (ADR-4463).
  Hub and every device with a CI controller slew their clock by at most 500 ppm: that bound is a requirement of this runbook, and the controller's allowance of 0.2 % is built on it (`CLOCK_DRIFT`).
  `ntpd` and `systemd-timesyncd` keep the bound by themselves, as the kernel's own slewing does.
  `chronyd` does not: its default is about 83333 ppm, so set `maxslewrate 500` in `chrony.conf` on both sides.
  A wall clock set back alone makes no start younger, nor does a suspended Linux host.
  Two cases are not covered: a hypervisor that stops every clock of the guest while the wall clock afterwards is behind by less than the start's true age, and clocks of hub and device that run apart by more than 0.2 %.
  On a system without `CLOCK_BOOTTIME` a suspended host counts like the first one.
  Then a start given before a closure may run its check without the Review 1.
  After such a pause restart the hub: every start no controller has read yet is then over (`pull_request_left`), and the admin gives it again.
- `TEST`-variables (`AGENT_HUB_TEST_*`) are for the test suites only.
- **Update the hub before the runners.**
  A release may relax a limit the runners rely on; the hub of a release
  admits the runners of the release before it, not always the other way round.
  A new hub check that needs a newer runner is gated on the feature that runner announces (the compatibility window, [platform-release.md §0.2](platform-release.md#02-release-order-and-the-compatibility-window)).
  A refusal of an outdated runner names `runner_outdated`, and an older device keeps reading its former code for it.
  Check H3b admits the review comments of older runners (gated on `review.once`); the checks H3a and H3c refuse every registration without their field, also from an older runner.
  Check H3e refuses every `github.update_pull_request` without `ready_target` from a runner below version 7 or of an unknown version with `runner_outdated` (ADR-1932, `policy.GATE_WORK_MINIMUM`); a runner from 7 without `ready.hub` passes, and `MINIMUM` stays 6.
  Example (ADR-048): runners that push
  every 100 ms meet `429` at a hub that still admits one push per 250 ms. Roll out the hub first, then the runners.
  Exception: since the hub answers an org invitation lookup only with the proof of the code (`lookup_sig`, 03-api.md
  §4.1, `contracts/changes/LOOKUP-PROOF.md`), runners and `agent-platform` tools from before that change must be
  updated before they enroll in or join an org; their platform invitations are answered as before.
  Exception: a release that raises the minimum runner version (`MINIMUM`, since ADR-1932 only for VM operation) releases its runners first, then its hub ([KONZEPT E-89](../KONZEPT.md#e-89), [platform-release.md §1.2](platform-release.md#12-a-release-that-raises-the-runner-version)).

## 2. Configuration (`AGENT_HUB_*`, fail-closed)

`PUBLIC_URL` (origin; its host is the WebAuthn RP ID – changing it invalidates every passkey), `DATABASE` (writer
DSN), `SIGNING_KEY` (Ed25519 seed hex), `HUB_KEY_ID` (`[a-z0-9-]{1,64}`), `PLATFORM_ROOT_KEY`, `HOST`, `PORT` (8788),
`STATIC_DIR`, `DEVICE_ONLINE_SECONDS` (30), `PLATFORM_BUDGET_USD_PER_ORG_DAY` (empty = unlimited), `MODEL_CATALOG`,
`TRUSTED_PROXIES`, `FORWARDED_HEADER` (§4), `DOWNLOADS_DIR` (optional; the runner downloads of an own device,
ADR-074 §7), `COMMIT` (the full SHA of the commit the hub image was built from; set in the image from its build
argument, never in the host's environment file; unset or malformed is reported as `unknown` by `GET /v1/health` and
never stops the start; a hub from before this setting refuses it, so an environment's image build sets it only once
the environment's branch contains it, [platform-release.md §0.1](platform-release.md#01-which-commit-runs)).
`RELAY_ORIGIN` (optional; `wss://<host>` of the hub's relay process, §2.6; without it the data between two devices passes the device sockets of this process).
`OWNER_DATABASE` is for `migrate` and `restore` only and refused in the hub process.
Any other `AGENT_HUB_*` name is refused; the
error names the variable and the rule, never the value.

**One set per environment** ([ADR-758](../adr/758-three-environments-each-follows-its-branch.md) section 4).
There
are three hubs - DEV (`https://dev-agent.dfx.swiss`, branch `develop`), STG (`https://stg-agent.dfx.swiss`, branch
`staging`) and production (`https://agent.dfx.swiss`, branch `main`) -, each with its own database and its own
values; DEV and STG never get a secret, a key or data of production.
The report token of an operations source (§2.7, [ADR-4755](../adr/4755-operations-sources-are-registered-and-report-to-the-hub.md) point 5) does not break this rule: it lies with the reporter on the host of the environment, never in the hub process of that environment or its settings (`AGENT_HUB_*`).
It only writes the results of its own source at the hub that made it, and it reads nothing.
An operator registers for a new environment:

- What: `PUBLIC_URL`
  - Per environment: the environment's origin; its host is the WebAuthn RP ID, so accounts and passkeys exist per environment
- What: `SIGNING_KEY`, `HUB_KEY_ID`
  - Per environment: a new Ed25519 seed and a key ID that names the environment; never the seed of another hub
- What: `PLATFORM_ROOT_KEY`
  - Per environment: a root key generated for the environment; the operator CLI is enrolled per environment
- What: `DATABASE`, `OWNER_DATABASE`
  - Per environment: a database with its own two roles and passwords; no dump, restore point or export of production is loaded
- What: `TRUSTED_PROXIES`, `FORWARDED_HEADER`
  - Per environment: the environment's own reverse proxy (§4), with a certificate for its host
- What: web build (`STATIC_DIR`)
  - Per environment: built with the environment's root key (`VITE_PLATFORM_ROOT_KEY`): the key is compiled in, so the hub image of one environment never serves another
- What: DNS and certificate
  - Per environment: the environment's host; no further name is needed
- What: GitHub
  - Per environment and organization ([ADR-1778](../adr/1778-github-access-is-the-organizations-decision.md), owner decisions of 2026-12-19): each hub holds the installation of its own organization only, provisioned for that hub (§2.1 step 4, `AGENT_HUB_GITHUB_APP_PROVISIONED`); the real DFX credentials (the App "DFX Agent" 6080269, the OAuth App of the device flow, the CI app) exist on PRD only
  - DEV and STG: their own organizations and a test GitHub account's App or the GitHub double on synthetic data (`AGENT_HUB_GITHUB_API_URL`), or none; never a real DFX App, key, token or central record of one, and no credential is copied between environments.
    A credential whose record names another environment, organization or key is not loaded: the start writes `agent-hub: github.credential_not_loaded environment=<env> reason=<reason>` and the hub reads and writes nothing for any organization
  - Since the owner's rule of 2026-12-19 ([hub-only-merge-github-enforcement.md](hub-only-merge-github-enforcement.md#production-only)) no App of DEV or STG is installed on a DFX repository or holds any real access to one, not even read-only; the App "DFX Agent" and every real DFX credential exist only in production.
    DEV and STG test against isolated synthetic fixtures only, with their features kept on; for the approval gate see the open point in ADR-871.
- What: model access
  - Per environment: model provider keys, management key and operator subscriptions of its own; never those of production
- What: runner devices
  - Per environment: paired with this hub only (`AGENT_RUNNER_HUB_URL`, `AGENT_RUNNER_PLATFORM_ROOT_KEY` of the environment); a device serves one environment
- What: operator CLI and sessions
  - Per environment: `--hub` names the environment's origin; the passkeys, accounts and enrollments of another environment do not exist here

Nothing is registered for push (the hub creates its VAPID key in its own database) or for passkeys (bound to the
host of `PUBLIC_URL`).

### 2.1 The reader of the core repositories' pull requests (ADR-1137, rule E-83)

The hub reads the pull requests of the core repositories of `docs/a38.md` itself with a read-only GitHub App of its own.
With the same installation the job `pulls.linked` reads only whether a named linked pull request of any other repository it reaches ended (ADR-1316 D-2).
Since the owner's decision of 2026-12-19 no new App is created for it: an operator sets up no further reader App, the existing reader runs as it is, and the single-App work replaces it by "DFX Agent" ([hub-only-merge-github-enforcement.md](hub-only-merge-github-enforcement.md)).
Which repositories the hub reads and writes is the organization's decision ([ADR-1778](../adr/1778-github-access-is-the-organizations-decision.md)): the installation belongs to the organization `AGENT_HUB_CORE_REPOS_ORG`.
Its scope is what the installation reaches as GitHub reports it (`/installation/repositories`, read every five minutes) and the organization lists (its core list and overview setting), never another organization's.
Only production holds a real DFX installation; DEV and STG provision the installation of their own organization on a test GitHub account or the GitHub double with synthetic data, or none, and never a real DFX credential.
A credential is loaded only with its provisioning record (step 4); without it, or with a record of another hub origin, organization, API or key, the hub starts, loads nothing, names the reason in one line `agent-hub: github.credential_not_loaded environment=<env> reason=<reason>` and reads and writes nothing for any organization.
Since 2026-12-19 DEV and STG get no real DFX reader App and no real access to a DFX repository at all; their reader reads only through their own organization's installation on a test account or the GitHub double (§2.3).
The reader's behavior is tested there against isolated synthetic fixtures rather than switched off; until such a fixture source is provisioned for the reader, its answers in DEV and STG say `reader: "not_configured"`, a gap of the single-App work, not a decision to keep the feature off.
The variables below exist from the release that carries the App client of ADR-1137 on; a hub before it refuses every unknown `AGENT_HUB_*` name, so set them only once the environment's branch contains that release.
Without them the reader does not run and every answer of the pull request routes says `reader: "not_configured"`.
A partial or malformed set of the three App variables refuses the hub's start; the message names the variable and never its value.
With them the job `pulls.read` reconciles every listed repository every 60 seconds (300 below 1,000 remaining points of a REST budget or the GraphQL quota) and writes the reader's state on every core repository.
Beside it the job `pulls.ready` builds the facts of the pull requests a merge waits for, with the same rate budget (ADR-2939).

1. **The webhook secret** (platform operator): `agent-platform github webhook create --owner DFXswiss` (or `POST /v1/platform/github-hooks {"owner":"DFXswiss"}`) answers the secret once; keep it only for the next step.
   A second hook of the same owner is a rotation (ADR-798 A1.2): the older secret ends after one day.
   Within that day, enter the new secret in every webhook of DFXswiss that is signed with the older one, or remove that webhook at GitHub:
   - the organization webhook (DFXswiss → Settings → Webhooks, ADR-798 A1.7 step 2), where it still exists;
   - the webhook of the DFX GitHub App of ADR-681 (the App's settings → Webhook), where ADR-798 A1.7 step 4 was carried out.

   Which of them exist and deliver shows `agent-platform github webhook list` (`last_delivery_at` per hook) and GitHub's "Recent Deliveries" of each webhook.
2. **The App** (an owner of the GitHub organization DFXswiss): Settings → Developer settings → GitHub Apps → New GitHub App.
   - Name: one that says it reads for the hub; homepage: the hub's origin; installable only on this account.
   - Webhook: active, URL `https://agent.dfx.swiss/v1/github/webhooks`, content type JSON, the secret of step 1.
   - Repository permissions, each "Read-only": Metadata, Pull requests, Contents, Checks, Commit statuses, Issues, Actions; no organization or account permission and no write permission.
   - Events: Pull request, Pull request review, Pull request review comment, Issue comment, Check run, Check suite, Status, Push, Issues.
3. **Key and installation**: generate a private key (a `.pem` file) on the App's page, install the App on DFXswiss for all repositories (or at least every core repository, the private ones included), and note the App ID and the installation ID (the number in the installation's settings URL).
4. **The hub's service environment** (the same place as the other secrets of section 1, never a file of the repository):
   - `AGENT_HUB_GITHUB_APP_ID`: the App ID.
   - `AGENT_HUB_GITHUB_APP_INSTALLATION_ID`: the installation ID.
   - `AGENT_HUB_GITHUB_APP_KEY`: the private key, the whole `.pem` file in base64 on one line (`base64 -w0 key.pem`); delete the downloaded file afterwards.
   - `AGENT_HUB_CORE_REPOS_ORG`: the ID of the organization this installation belongs to in this environment (on DEV and STG the ID of their own organization, never production's).
   - `AGENT_HUB_CORE_REPO_ALIASES`: the names of the core repositories `docs/a38.md` does not name, as `api=DFXswiss/<name>,internal=DFXswiss/<name>`.
   - `AGENT_HUB_GITHUB_API_URL`: the GitHub API origin of the installation, `https://api.github.com` on PRD; there is no default, and without it no credential loads.
   - `AGENT_HUB_GITHUB_APP_PROVISIONED`: the provisioning record of exactly this hub, `origin=<AGENT_HUB_PUBLIC_URL origin>;org=<the organization ID above>;key=<SHA-256>;api=<AGENT_HUB_GITHUB_API_URL>;writer=<yes|no>`.
     The SHA-256 is that of the key's public key, `openssl pkey -in key.pem -pubout -outform DER | sha256sum`.
     `writer=yes` makes this installation the merge executor's token source where no shared provider is configured (ADR-1778 section 5); the read-only reader App of PRD gets `writer=no`.
     The record guards against a credential copied or configured by mistake; it is not signed, so whoever can set the hub's environment is trusted with it.
5. Restart the hub; no line `agent-hub: github.credential_not_loaded` may appear, and the summary route `GET /v1/orgs/{org}/pulls/summary` names every core repository with its `read_at`, and an error per repository (`not_installed`, `forbidden`, `alias_unmapped`) says what is missing.
   A repository whose entry of `core_repos.json` says `when: reached` (`21gifts/app`, `21gifts/api`) is missing there without an error until the App reaches it ([ADR-2869](../adr/2869-a-core-repository-of-a-second-organization-counts-once-the-app-reaches-it.md)).

These settings are only for a hub without the one App of DFX Agent (ADR-1759): where `AGENT_HUB_DFX_APP_KEY_SOCKET` is set, the core pull reader, the glance and the central builds read through that App.
The hub then refuses to start while any of `AGENT_HUB_GITHUB_APP_ID`, `AGENT_HUB_GITHUB_APP_INSTALLATION_ID` and `AGENT_HUB_GITHUB_APP_KEY` is set next to it (no parallel credentials).
Remove the three when the hub switches to the one App.

Rotating the key: generate a new private key on the App's page, replace `AGENT_HUB_GITHUB_APP_KEY` and the key's SHA-256 in `AGENT_HUB_GITHUB_APP_PROVISIONED` together, restart, then delete the old key at GitHub.
Moving a credential to another hub is provisioning it anew for that hub's environment and organization; a credential copied without a new record is not loaded there.
A lost key is revoked by deleting it on the App's page; the App can only read, never write.

Rotating the webhook secret (a platform operator and an owner of DFXswiss together, all within one day):

1. `agent-platform github webhook create --owner DFXswiss` answers the new secret once; the older secret stays valid for one more day.
2. Enter the new secret in every webhook of DFXswiss that delivers to the hub: the organization webhook (where it exists), the webhook of the DFX GitHub App of ADR-681 (where it exists) and the webhook of this reader App (step 2 above).
3. In GitHub's "Recent Deliveries" of each of them, redeliver one delivery and check that the hub answers `200`; `agent-platform github webhook list` shows a `last_delivery_at` for the new hook.
4. The older hook ends by itself after the day, or at once with `agent-platform github webhook retire --id <id>` once step 3 succeeded for every webhook.

A webhook missed in step 2 is refused (`401 signature_invalid`, counted per reason) once the older secret ended; the reconciliation keeps the core repositories at most 60 seconds behind meanwhile, but every other use of the deliveries (ADR-798) waits for its fallback.

### 2.2 The merge executor's writer (ADR-1660 section 7)

The merge executor merges with the one existing GitHub App of DFX Agent (`dfx-agent`, App 6080269; the owner's decision of 2026-12-19, superseding a separate merge App of ADR-1316 D-1), through the hub's shared credential provider (`merging.policy.TokenSource`).
It asks for a short-lived token per repository the hub keeps for the organization, listed and coordinated (ADR-1660 section 1), and per operation (`READ`, `WRITE` of `merging.github_writer`), never installation-wide.
There is no App, installation or variable of its own for merging, and the merge writer holds no key: the provider holds the hub's key of App 6080269; no App is created and no key is copied for it.
Without the shared provider the executor's writer stays fail-closed: it claims nothing, and every merge request waits (the assessor, ADR-1688, is put in place by the switch alone).
The one exception is an operator's decision for a DEV or STG organization: a provisioning record with `writer=yes` makes that organization's own installation the token source where no shared provider is configured (§2.3, ADR-1778 section 5).

1. **The shared provider**: a `merging.policy.TokenSource` set as `context.github_tokens` in every hub process at the hub's start, before `agent_hub.app._merging_started` reads it for auto-merge's hand-over and before the first pass of the job `merging.execute`, which wires the writer once per process (a provider set later stays unused until the next restart).
   It must give only tokens of App 6080269's DFXswiss installation for exactly the asked repository and permissions.
   It needs `AGENT_HUB_DFX_APP_*` with the key over the secrets socket (ADR-1759, #1770) and `AGENT_HUB_CORE_REPOS_ORG`; it needs nothing of the reader App of §2.1 (no `AGENT_HUB_GITHUB_APP_*`, provisioning record or `AGENT_HUB_GITHUB_API_URL`).
   The writer merges only a repository the installation the organization chose reaches, as GitHub reports it to the provider (read in the job at most every 300 seconds), and the organization lists (ADR-1778 section 5); any other is refused `not_found` before a token.
   Without a token source the writer stays `Unconfigured` and the executor claims nothing.
   Every finished auto-merge link then waits `executor_unavailable`, since no device merges (WP-29a), and a person merges what cannot wait.
   With `merge_executor` on, the start then writes once `merging.writer_not_wired reason=<reason>`, never a value.
   The reasons: `provider_invalid` (`github_tokens` is no provider), `provider_no_organization` (`AGENT_HUB_CORE_REPOS_ORG` unset), `provider_no_scope`, `no_token_source` (neither the provider nor an installation of §2.1), `not_writer` (an installation of §2.1 without `writer=yes`).
2. **GitHub's side** stays as it is: no ruleset, branch protection, role or installation is changed by this runbook.
3. **The switches**: `merge_requests` and `merge_executor` on for the environment in `src/agent_hub/features.json` (a reviewed change), then a release.
   The executor still refuses every request with `merge_criteria` until the switch `merge_criteria_hub` is on for the environment in the same way and the hub keeps the request's workgroup's own merge criteria, separate duties and protected branches (ADR-1316 D-7; they live in device-held settings, and the hub's own conditions never stand for them).
4. Restart the hub: no line `merging.writer_not_wired`; at the executor's first pass (30 seconds after the start) the log line `merging.execute wired the shared provider` says the executor runs with it.
5. **Who manages merges**: every admin of the organization sets grants (`merge-grants`) and freezes by the role (ADR-1660 as amended on 2026-12-29), and nothing has to be set up for it.
   An admin may give a member who is no admin the same right (`POST /v1/orgs/{org}/merge-managers` `{person_id}`); everyone else is refused with `not_merge_manager`.

Emergency stop: an admin or a merge manager (step 5) sends `PUT /v1/orgs/{org}/merge-freeze {"frozen": true}` at once; the workgroup's auto-merge switch stops the hub's own paths.
Taking the shared provider away stops every write within the life of the last token it gave.

### 2.3 A DEV or STG organization's installation on the GitHub double (ADR-1778 section 5)

A DEV or STG hub never holds a real DFX credential; its organization gets an installation of its own on the GitHub double, on synthetic data, so the reader, the merge executor and every other GitHub path run the same code as on PRD.
The double serves the App's JWT, installation tokens narrowed to one repository, the hub reader's queries and the merge; it runs on the hub's host and is reached only on the loopback.

1. **Key pair** for this hub only: `openssl genrsa -out app.pem 2048` and `openssl pkey -in app.pem -pubout -out app.pub`; never a key of a real App.
2. **Seed**: `python -m agent_doubles.github.hubseed --public-key app.pub --account <account> --repo <account>/<name> [--repo ...] > github-double.json` (App 4242, installation 77, `contents` and `pull_requests` at write; `--app-id` and `--installation-id` change them).
   The repository names are labels of synthetic data on the double: names of `core_repos.json` (for example the account `DFXswiss`) are listed by the organization's core list and admitted by the merge grants of the mandate; any other name the organization adds through its repository overview setting.
3. **The double** as a service of the host: `python -m agent_doubles.github --seed github-double.json --host 127.0.0.1 --port 8790`; its state lives in memory and is seeded anew at every start.
4. **The hub's service environment**: `AGENT_HUB_GITHUB_APP_ID=4242`, `AGENT_HUB_GITHUB_APP_INSTALLATION_ID=77`, `AGENT_HUB_GITHUB_APP_KEY` the base64 of `app.pem`, `AGENT_HUB_CORE_REPOS_ORG` the DEV or STG organization's own ID and `AGENT_HUB_GITHUB_API_URL=http://127.0.0.1:8790`.
   `AGENT_HUB_GITHUB_APP_PROVISIONED=origin=<this hub's origin>;org=<organization ID>;key=<SHA-256 of app.pub in DER>;api=http://127.0.0.1:8790;writer=yes` (§2.1 step 4; `writer=yes` lets the executor merge on the double).
5. Restart the hub: no line `github.credential_not_loaded`; the summary route shows the organization's repositories with `read_at`, and with `merge_executor` on the log line `merging.execute wired the organization's installation` says the executor merges there.

Without the double and these settings the DEV or STG hub holds no installation: it reads and writes nothing on GitHub and keeps running.
While the containment of ADR-1759 section 0 holds, a DEV or STG hub leaves `AGENT_HUB_GITHUB_APP_*` unread (its start writes `agent-hub: dfx_app.disabled reason=not_production ignored=...`), so steps 1 to 5 take effect only once that containment is lifted or narrowed by its own reviewed change.

### 2.4 Every event through both kinds of webhook (ADR-1937 W2, ADR-2032 S2; added 2026-12-22)

The hub accepts a delivery signed with the secret of an active hook.
An `owner` hook (every hook before 2026-12-22) speaks only for its own GitHub owner; an `app` hook is the webhook of a GitHub App and, while the hub's switch `github_hook_kinds` is on, speaks for an installation of that App that a public organization of the platform has bound (`PUT /v1/github-identities/{id}/installation`).
That binding is an unverified choice of the organization's admin: the hub calls no GitHub to check it (Review 1 of #2092).
It protects this much: a delivery is stored only when GitHub signed it with the App's webhook secret, so the installation exists and is the App's, and some public organization of the platform named it.
It does not prove that the organization owns or installed that installation.
So, until package S5 of ADR-2032 replaces the binding by GitHub's own installation facts (`gh_installation`), an `app` hook's deliveries are stored and fed to the platform devices' sealed feed but never handed to the pull reader, whose rows the members of an organization read (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`); operators see only their counts.
With S2 alone, the deliveries of owners without a hook of their own are stored for the mirror's later projection and replay (S3) and feed no reader.
An `app` hook's delivery is refused `403` and counted
- with the reason `installation` when its installation is bound by no public organization, or when it names none - `github_app_authorization`, `security_advisory` and a `ping` that names another App, each only when it names an owner (an App's own `ping` names no installation and is accepted when its `hook.app_id` is the hook's App; its stored row is the App's account's);
- never with the reason `owner`.
A delivery through either kind of hook whose owner cannot be read (a repository without a valid full name or whose owner login differs from it, an installation event without its account) is malformed: it is refused `400` and counted with the reason `owner_unread` (since 2026-12-27; before `403`, `owner`).
Switching it on for an environment is a one-line change of `src/agent_hub/features.json` in a pull request.
Only the owner of the GitHub organizations and of the App can take the steps below; no pull request does them.

**Permissions per event.**
Checked on 2026-12-22 against GitHub's page "Webhook events and payloads" (78 events): an App receives an event only with the permission the page names, at least at read level, and only once subscribed to it.

| Permission (read level unless named) | Events an App then receives |
|---|---|
| Repository: Metadata | `label`, `public`, `repository`, `star`, `watch` |
| Repository: Contents | `commit_comment`, `create`, `delete`, `fork`, `gollum`, `push`, `release`, `repository_dispatch`, `workflow_dispatch` |
| Repository: Pull requests | `pull_request`, `pull_request_review`, `pull_request_review_comment`, `pull_request_review_thread` |
| Repository: Issues | `issue_comment`, `issues`, `issue_dependencies`, `issue_relates_to`, `sub_issues` |
| Repository: Pull requests or Issues | `milestone` |
| Repository: Checks (write for the actions `requested`, `rerequested` and `requested_action`) | `check_run`, `check_suite` |
| Repository: Commit statuses | `status` |
| Repository: Actions | `workflow_job`, `workflow_run` |
| Repository: Deployments | `deploy_key`, `deployment`, `deployment_status`, `deployment_protection_rule`, `deployment_review` |
| Repository: Administration | `branch_protection_configuration`, `branch_protection_rule`, `security_and_analysis` |
| Repository: Administration (also) | `secret_scanning_custom_pattern`, `repository_ruleset` (or the organization's) |
| Repository: Code scanning alerts | `code_scanning_alert`, `code_scanning_analysis` |
| Repository: Dependabot alerts | `dependabot_alert` |
| Repository: Secret scanning alerts | `secret_scanning_alert`, `secret_scanning_alert_location`, `secret_scanning_scan` |
| Repository: Repository security advisories | `repository_advisory` |
| Repository: Discussions | `discussion`, `discussion_comment` |
| Repository: Pages | `page_build` |
| Repository: Packages | `registry_package` |
| Repository: Merge queues | `merge_group` |
| Repository or organization: Projects | `project`, `project_card`, `project_column` |
| Organization: Members | `member`, `membership`, `organization`, `team`, `team_add` |
| Organization: Administration | `org_block`, `repository_ruleset` (or the repository's) |
| Organization: Custom properties | `custom_property`, `custom_property_values` |
| Organization: Personal access token requests | `personal_access_token_request` |
| App: Meta | `meta` |
| None (sent to every App) | `installation`, `installation_repositories`, `installation_target`, `ping` |
| None (sent to every App, also) | `github_app_authorization`, `security_advisory` |

- Only an organization or repository webhook gets `package`, `projects_v2`, `projects_v2_item`, `projects_v2_status_update`, `repository_import` and `repository_vulnerability_alert`; the page also names an organization permission "Projects" for the three `projects_v2` events, which no App receives.
- `marketplace_purchase` and `sponsorship` belong to a Marketplace listing and a sponsored account, which the platform has neither of.
- Each permission above at read level, and Checks at write, which the App already holds (ADR-1759), is what plan section 7 of [github-request-inventory.md](../github-request-inventory.md) names; the organization permission "Webhooks" is part of open decision O-3 below and not of these steps.
- Amended on 2026-12-23: decision O-3 is yes, so the organization permissions Members and Administration at read are part of step 3 (step 6); Webhooks at write follows only once KONZEPT E-62 names the exception from E-62 and KM-36 (step 8 of the order below).

**The owner's steps, each with its check.**
Take them in this order: an owner whose deliveries so far come only through the App keeps a live `owner` hook through the change, so the devices keep reading it as hooked (the feed names the owners of `owner` hooks only).
Amended on 2026-12-23: for the production hub as it stood on 2026-12-23, the order of "From the starting state of 2026-12-23" below applies instead of steps 1 to 5, because step 1 is there a rotation of a live secret for the main organization.

1. For every organization that installed the App, its organization webhook (a platform operator and an owner of the organization):
   `agent-platform github webhook create --owner <login>` answers the secret once; at GitHub, the organization's Settings → Webhooks → Add webhook: URL `<hub origin>/v1/github/webhooks`, content type JSON, that secret, "Send me everything".
   A second hook of the same owner is a rotation: the older `owner` hook of that login ends after one day, so enter the new secret within that day in every webhook still signed with the older one (§2.1).
   Check: GitHub's `ping` of the new webhook is answered `200`, and `agent-platform github webhook list` shows the hook of kind `owner` with a `last_delivery_at`.
2. The App's own webhook (a platform operator and the owner of the App), once the switch `github_hook_kinds` is on in the environment:
   `agent-platform github webhook create --owner <login of the account the App belongs to> --app <the App's numeric ID>` answers the secret once; at GitHub, the App's settings → Webhook: active, URL `<hub origin>/v1/github/webhooks`, that secret.
   A second `app` hook of the same App is a rotation of that App's hooks only; it never ends an `owner` hook.
   Check: GitHub's `ping` of the App's webhook is answered `200` (it names the App, `hook.app_id`), and `agent-platform github webhook list` shows the hook of kind `app` with the App's `app_id` and a `last_delivery_at`.
   Amended on 2026-12-23: the App's webhook takes this secret only while the running hub's `GET /v1/config` reports `features.github_hook_kinds` `true` and the hub hands an `app` hook's deliveries to the pull reader (S5 lifts `agent_hub.webhooks.relay.APP_HOOK_HANDOFF`).
   Before that, this step creates the hook only; the order below does so in its step 2 and moves the App's webhook in its later step 5.
3. In the App's settings, the permissions of the table above and the subscription to every event the page offers an App.
   Check: the App's settings list each event of the table as subscribed.
   The hub's App alarm (`GET /v1/platform/github-budgets`, `apps[].missing`) checks less: only that the App sends the ten events today's readers need (`agent_hub.github_budgets.view.WANTED_EVENTS`, compared with the events an executor read from GitHub's `GET /app`).
   The other events of the table stay unchecked by the hub until the plan's `GET /v1/platform/github-mirror` (package S1) lists the App with no missing event.
4. Each organization whose installation the App's webhook should speak for binds it on the platform: an active admin of the organization chooses it with `PUT /v1/github-identities/{id}/installation` (ADR-1759 section 1).
   Check (read-only, the hub's owner connection), within an hour of the installation's next delivery, by stored columns only, never a body, over the index `github_delivery_raw_received`:
   `SELECT seq, event, action, owner FROM hub.github_delivery_raw WHERE hook_id = '<id of the app hook>' AND owner = '<login of the installation's account>' AND received_at > now() - interval '1 hour' ORDER BY seq DESC LIMIT 5` names it.
   The refusal counter has no key per installation (`hub.github_delivery_count` counts per day, outcome and reason), so it cannot tell one installation's refusals.
   Amended on 2026-12-23: this choice is the installation the hub acts with for the organization (`agent_hub.dfx_app.binding`); for the provider's organization it is set already, and changing or clearing it refuses every operation of the provider ("Never" at the end of this section).
5. In every organization that installed the App, accept the new permissions (Settings → GitHub Apps → the App → review the request); only after step 4, because the hub stores the acceptance only for a bound installation.
   Check (read-only, the hub's owner connection), within a day of the acceptance, by stored columns only: `SELECT seq, received_at FROM hub.github_delivery_raw WHERE event = 'installation' AND action = 'new_permissions_accepted' AND owner = '<login of the installation's account>' AND received_at > now() - interval '1 day'` names the acceptance.
   Amended on 2026-12-23: the hub stores the acceptance only when it arrives through an `app` hook for a chosen installation, and GitHub sends it once, when the organization accepts.
   An acceptance made while the App's webhook is still signed with an `owner` hook is refused with the reason `owner` and never stored, so its only check is at GitHub (step 8 of the order below).
6. Decision O-3 of the plan (the organization permission "Webhooks", and who sends a redelivery): yes; the hub's own executor sends the redelivery.
   It is part of step 3, and its check is the comparison of the organization webhook's deliveries of package S1.
   Amended on 2026-12-23: its organization permissions are Members and Administration at read, which each organization's owner accepts in step 5; Webhooks at write is set only once KONZEPT E-62 names the exception from E-62 and KM-36.
   The comparison of the organization webhook's deliveries needs the exception from E-62 and KM-36 for that access, which stays open until KONZEPT E-62 names it; until then it is not built, and after it comes with S1c, behind its switch.
7. Open decision O-5 of the plan (the webhook of the reader App of ADR-1137): the owner's to decide; nothing of the platform presumes it.
   If decided yes, deactivate that webhook in the reader App's settings once steps 1 to 5 are done; check: no delivery of that hook's target arrives for an hour (the `X-GitHub-Hook-Installation-Target-ID` header of the stored deliveries).

**From the starting state of 2026-12-23 (added 2026-12-23).**
The state, read at GitHub on 2026-12-23 without a change: the App's webhook is active with one URL, the production hub's webhook route, and is subscribed to ten events (`check_run`, `check_suite`, `issue_comment`, `issues`, `pull_request`, `pull_request_review`, `pull_request_review_comment`, `push`, `status`, `workflow_run`).
The App holds no organization permission yet and is installed on four organizations and on one account of a person.
The main organization has no organization webhook, and the production hub holds exactly one hook, of kind `owner`, for the main organization.
So every delivery comes through the App's webhook, signed with that `owner` hook's secret.
Of the main organization, every delivery that names one of its repositories or the organization itself is stored and handed to the pull reader.
A delivery that names neither speaks, on the `owner` path, for its sender (`agent_hub.webhooks.deliveries.owner_of`), so the main organization's `installation` and `installation_repositories` deliveries are refused with the reason `owner` today.
Every other installation's deliveries are refused with the reason `owner`.
The development and staging hubs receive no real delivery (ADR-1937 section 4.10) and hold no key of the App (ADR-1759 section 0); every step below is a step on the production hub and at GitHub.

The rules of the code the order rests on:

- A new `owner` hook keeps the older `owner` hooks of the same owner valid for 86 400 seconds and then retires them (`agent_hub.webhooks.store.ROTATE_GRACE_S`, `ROTATES`).
  `agent-platform github webhook create` names them in `rotated`, and `agent-platform github webhook list` shows each with its `retired_at`: that time is the deadline of the rotation.
- A new `app` hook retires the older `app` hooks of the same App after 86 400 seconds in the same way, never an `owner` hook (`ROTATES`), and it can be created only while the hub's `GET /v1/config` reports the switch `github_hook_kinds` on (`agent_hub.webhooks.routes.post_hook`).
- A delivery is accepted with the secret of any active hook, so while two hooks are active a delivery signed with either secret is accepted, also one in flight or sent again from GitHub's list; after the older hook's `retired_at` its secret is refused with the reason `signature`.
- A delivery of an `app` hook is stored and fed to the devices but is not handed to the pull reader until package S5 (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`), and only an `owner` hook makes its owner live for the devices (`store.FEED_HOOKS`).
- `check_run` `rerequested` and `requested_action` and `check_suite` `requested` and `rerequested` reach only the App's webhook (the table above, plan section 7).
  So the App's webhook stays signed with an `owner` hook's secret until the production hub runs the code of S5 that hands an `app` hook's deliveries to the pull reader: everything handed to the pull reader today stays handed on.
- The switch `github_hook_kinds` changes nothing for a delivery signed with an `owner` hook (`agent_hub.webhooks.intake._app_path`), and every hook of production is one today.
  While the hub reports it off, an `app` hook is checked as an `owner` hook of the account the App belongs to.
- The binding an `app` hook's delivery needs (`store.BOUND_LOCK`) is no binding of a webhook: it is an organization's choice of the installation the hub acts with through the App (`hub.github_app.installation_id` and `account_id`, ADR-1759 section 1, `agent_hub.dfx_app.binding`), and an `app` hook's delivery of an installation no public organization chose is refused with the reason `installation`.
  For the provider's organization (the hub's setting `AGENT_HUB_CORE_REPOS_ORG`) the provider checks that choice at every verification (`agent_hub.dfx_app.provider.DfxAppProvider.verify`).
  No choice (`installation_unbound`), two different choices (`installation_ambiguous`) or a choice other than the setting `AGENT_HUB_DFX_APP_INSTALLATION_ID` (`installation_mismatch`) refuses every operation of the provider: the merges, the coordination writes, the approval check and the ledger's reads through it.
  The provider accepts only an installation on an account of type Organization.
- The alarm `agent-hub-github-hook-silent` counts only `owner` hooks: an owner with open pull requests none of whose active `owner` hooks had a delivery for 30 minutes - a hook without any delivery counted from its creation - is alarmed (`agent_hub.github_budgets.store.owners`, `view.HOOK_SILENT_S`).
  An `app` hook is not part of it.

The checks read stored columns and counts only, never a body, over the hub's read-only owner connection:

- Refusals by reason: `SELECT day, reason, count FROM hub.github_delivery_count WHERE outcome = 'refused' AND day >= current_date - 1 ORDER BY day, reason`.
- Which webhook delivers through a hook: `SELECT headers ->> 'x-github-hook-installation-target-type' AS target, count(*) FROM hub.github_delivery_raw WHERE hook_id = '<hook id>' AND received_at > now() - interval '1 hour' GROUP BY 1` (`organization` for an organization webhook, `integration` for the App's).
- The choices of the App's installation, with the joins of `agent_hub.webhooks.store.BOUND_LOCK` and `agent_hub.dfx_app.binding.BOUND`, so a row names an installation exactly when a delivery of it through the `app` hook would be stored, and the row of the provider's organization is the choice the provider checks:
  `SELECT c.owner_id AS org_id, a.installation_id, a.account_id FROM hub.github_app a JOIN hub.credential c ON c.id = a.identity_id JOIN hub.org o ON o.id = c.owner_id WHERE a.app_id = <the App's ID> AND c.kind = 'github' AND c.owner_kind = 'org' AND NOT o.private ORDER BY 1, 2`.

*The part to do now.*
It keeps the App's webhook on an `owner` hook; its only deadline is the one between steps 3 and 3a.

- **Step 0:** A condition, no change: before step 2, the production hub's `GET /v1/config` reports `features.github_hook_kinds` `true`; until it does, step 2 waits, and nothing is done at GitHub.
  The switch is `github_hook_kinds` in `src/agent_hub/features.json` (its activation pull request is #2185), and a running hub reports its value in `features` of `GET /v1/config`.
  It is the precondition of step 2 only; every other step of this part needs nothing merged or released.
  Check: the refusals by reason of the day before and after the hub first reports the switch on differ by no new reason, and the main organization's `owner` hook keeps a growing `last_delivery_at`.
  Way back: a pull request that changes the switch's line in `src/agent_hub/features.json` back, released like any other; this way back holds only before the later step 5.
  A pause of a week: nothing changes for any delivery.
- **Step 1:** A check, no change (a platform operator with the hub's read-only owner connection and the hub's settings, production hub): every row of the choices query whose `org_id` is the setting `AGENT_HUB_CORE_REPOS_ORG` names the same installation, the setting `AGENT_HUB_DFX_APP_INSTALLATION_ID`, with its account, and that installation is the App's installation on the main organization.
  On production that holds already, because the provider refuses every operation otherwise.
  Only if that row has no installation: an active admin of the provider's organization sets exactly the installation of that setting and the ID of its account, both together, with `PUT /v1/github-identities/{id}/installation` on the organization's company record of the App (ADR-1759 section 1); nobody else, and no other value.
  This step has no way back, because it changes nothing; a choice that is set is never changed or cleared (Never, below).
  A pause of a week: nothing changes.
- **Step 2:** The `app` hook, made ahead of time (a platform operator, production hub, while its `GET /v1/config` reports the switch `github_hook_kinds` on; otherwise the hub answers `request_invalid`): `agent-platform github webhook create --owner <login of the account the App belongs to> --app <the App's numeric ID>`.
  Its secret is entered at GitHub only in the later step 5; until then nothing is signed with it.
  Check: `agent-platform github webhook list` shows the hook of kind `app` with the App's `app_id`, active and without deliveries, and the main organization's `owner` hook still active without `retired_at`.
  Way back: `agent-platform github webhook retire --id <id of the app hook>`.
  A pause of a week: nothing changes; the hook holds one of the 20 active places (`store.MAX_ACTIVE`), and it raises no alarm `agent-hub-github-hook-silent`, which counts `owner` hooks only (rules above).
  If its secret is no longer at hand when the later step 5 comes, a new `app` hook is made then; it retires this one after 86 400 seconds, which is harmless while nothing is signed with it.
- **Step 3:** The main organization's new `owner` hook (a platform operator, with the CLI on the production hub): `agent-platform github webhook create --owner <login of the main organization>`.
  This is the rotation of the live secret: `rotated` names today's hook, and its `retired_at` in the list, 86 400 seconds after this step, is the deadline of step 3a.
  The secret is shown once, to this operator; the people of steps 3a and 4 enter it, and the runbook never shows it.
  Check: the list shows both `owner` hooks of the main organization active, the older one with its `retired_at`.
  The new hook without a delivery raises no alarm `agent-hub-github-hook-silent` while the older one still receives the App's deliveries, because the alarm takes the newest delivery of all active `owner` hooks of the owner.
  Way back: none that stops the deadline; step 3a follows within the day.
  A pause past the deadline is the one failure of the whole order: every delivery of the App's webhook is then refused with the reason `signature` until step 3a is done, and the reader's reconciliation of §2.1 keeps the listed repositories current meanwhile.
  Its check, in every allowed order: the refusals by reason show `signature` growing on the day of the deadline; such a refused delivery is counted only, never stored.
  The alarm `agent-hub-github-hook-silent` fires too, at the older hook's `retired_at`, while an executor reports open pull requests of the main organization, because step 4 comes only after step 3a and the new hook has no delivery before it.
- **Step 3a:** The App's webhook (the App's owner, at GitHub, the App's settings → Webhook, within the day of step 3 and before the older hook's `retired_at`): the secret of step 3.
  The people of steps 3 and 3a may differ; this is the only deadline of the order.
  Check, within minutes: the older `owner` hook's `last_delivery_at` stops moving, the new `owner` hook's moves (its target query shows `integration`, and `organization` too once step 4 is done), and no new `signature` refusal appears.
  Then the older hook lapses by itself at its `retired_at`, harmlessly, and steps 4 and 6 have no deadline.
  Way back: a new `owner` hook of the main organization (step 3 again), whose secret goes into the App's webhook and, once step 4 is done, into the organization webhook within its day.
  A pause of a week: harmless; the state is today's with a new secret.
- **Step 4:** The main organization's organization webhook (the organization's owner, at GitHub, the organization's Settings → Webhooks → Add webhook): URL `<hub origin>/v1/github/webhooks`, content type JSON, the secret of step 3, "Send me everything", active.
  It comes only after step 3a's check holds, so the organization webhook's deliveries never hide a missed step 3a from the alarm; it has no deadline of its own.
  Check: GitHub's `ping` of the new webhook is answered `200`, and the target query of the new `owner` hook shows `organization`; its `last_delivery_at` moves since step 3a already, so it proves nothing here.
  Way back: delete the organization webhook at GitHub.
  A pause of a week: harmless.
  From here on every event of the main organization that both webhooks send reaches the hub twice, each copy signed by an `owner` hook of the main organization.
  That costs little and breaks nothing, and nobody removes it: the pull reader's queue keys its reads by pull request, and the devices' touch and wake are idempotent.
  GitHub's two webhooks give a copy a delivery ID of its own (V2 of `webhook-facts.md` is not confirmed by a source); should one ID come twice, the second copy is refused with the reason `replay`, which is harmless as well.
- **Step 6:** Each further organization, in any order, independent of the switch: a platform operator runs `agent-platform github webhook create --owner <its login>` (its `rotated` is empty, because no hook of that owner exists) right before the organization's owner adds its organization webhook at GitHub as in step 4; the two act together.
  A new `owner` hook without a delivery counts as silent from its creation, so if the organization webhook is not added within 30 minutes and the organization has open pull requests, the alarm `agent-hub-github-hook-silent` fires for it; that is expected then and ends with the webhook's `ping`.
  Check: as in step 4; its deliveries through its organization webhook are stored and handed to the pull reader, and the devices count it live.
  Its copies through the App's webhook stay refused with the reason `owner` until the later step 5, and are refused with the reason `installation` only after it while no platform organization chose its installation.
  Way back: `agent-platform github webhook retire --id <its hook id>` and the organization webhook deleted at GitHub.
  A pause of a week after the webhook is added: harmless.
  A pause between the CLI and GitHub: no delivery is lost (nothing is signed with the new secret yet), but the alarm above stays raised and the hook holds one of the 20 active places; retire it if the webhook is not added the same day.
- **Step 7:** An account of a person has no organization webhook: nothing is done for it now, and its deliveries stay refused as today.
- **Step 8:** The permissions of the plan's section 7 with decision O-3 (the App's owner, in the App's settings, after step 3a): the repository permissions Metadata, Pull requests, Issues, Contents, Commit statuses, Actions, Deployments and Administration at read, Checks at write as held, and the organization permissions Members and Administration at read.
  Each organization's owner accepts them (Settings → GitHub Apps → the App → review the request); until an organization accepts, its installation keeps the permissions it has, and the App's webhook delivers for it what those cover.
  Check, at GitHub only: the App's page in each organization's settings no longer offers a request to review.
  The hub cannot check it: GitHub sends `installation` `new_permissions_accepted` once, when the organization accepts, and while the App's webhook is signed with an `owner` hook that delivery names no repository and no organization, so it speaks for its sender and is refused with the reason `owner`, counted and never stored (`deliveries.owner_of`, `routes._check`).
  Webhooks at write is the credential of the exception from E-62 and KM-36 (ADR-1937 section 7, the E-94 row of key-model.md); it is set only after KONZEPT E-62 names that exception, in a step of its own with the same acceptance by each organization's owner.
  Until then the App holds Members and Administration at read only, and nothing uses an organization webhook.
  Way back: lower the permissions in the App's settings again.
  A pause of a week, also with some organizations not yet accepting: harmless.
- **Step 9:** The App's events (the App's owner, in the App's settings, at any time after step 3a).
  The projector of S3a (`agent_hub.ghmirror`) is built and projects `pull_request`, `issue_comment`, `label` and `repository` (`agent_hub.ghmirror.facts.ACTIONS`) while the hub's `GET /v1/config` reports the switch `github_mirror` on; every other event it counts as skipped.
  Every accepted delivery is stored whatever that switch reports, and a later version of the projector projects the stored rows again.
  The organization webhooks of steps 4 and 6 send every event, so each organization with one already brings `label` and `repository` and every further event through its `owner` hook.
  The App's owner subscribes the App to a further event when a package projects it and an installation without an organization webhook needs it; until the later step 5 the App's copies of every installation but the main organization are refused with the reason `owner`, so a subscription before it adds only copies of the main organization's events, which are second copies once step 4 is done.
  Check: the App's settings list the event as subscribed.
  Way back: unsubscribe it in the App's settings.

*The later part, once the production hub runs the code of S5 that hands an `app` hook's deliveries to the pull reader.*

- **Step 5:** The App's webhook moves to the `app` hook (the App's owner, at GitHub, the App's settings → Webhook): the secret of step 2, or of a new `app` hook made then.
  Precondition: the production hub runs a release in which the relay hands an `app` hook's deliveries to the pull reader (S5 lifts `agent_hub.webhooks.relay.APP_HOOK_HANDOFF`), its `GET /v1/config` reports the switch `github_hook_kinds` on (step 0), step 4's check holds, and step 1's check holds.
  Check, within minutes: the first real delivery gives the `app` hook a `last_delivery_at`, no new `signature` refusal appears, and `handoff_skipped` with the reason `app_hook` does not grow.
  The target query, read with `received_at > '<the time of the move plus five minutes, UTC>'` in place of the hour, shows `integration` for the `app` hook and `organization` only for the main organization's new `owner` hook; with the hour it still shows that hook's `integration` rows from before the move.
  The refusals with the reason `installation` then count two kinds, both expected: the deliveries of an installation no public organization of the platform chose, and the deliveries that name no installation at all - `github_app_authorization` and `security_advisory`, which reach every App, and a `ping` of another App (the list at the head of this section, `routes._check`).
  Each of these counts so only when it names an owner; one that names none is refused `400` and counted `owner_unread`.
  A `ping` is no general check here: GitHub lists a delivery for three days only, and a `ping` the hub stored already is refused with the reason `replay` (`409`); only a `ping` of the App's webhook listed within three days and not yet stored could be sent again from its "Recent Deliveries".
  Way back: a new `owner` hook of the main organization (step 3), whose secret goes into the App's webhook and into the organization webhook within its day.
  A pause of a week after it: harmless; the main organization's `owner` hook stays active for its organization webhook.
  After it, the App's copies of a further installation are stored once a platform organization chooses that installation; only a platform organization whose company record is not the provider's makes such a choice, by its own active admin, because the provider's organization holds exactly one choice, the provider's installation.
  Such a choice is also the installation the hub would act with for that organization (ADR-1759 section 1), and the provider accepts only an installation on an account of type Organization, so an account of a person can be chosen for the deliveries but never acted with.
  From then on the acceptance query of step 5 of the steps 1 to 7 above names an acceptance an organization gives after this step, for a chosen installation; an acceptance given before it, in step 8, was refused and is never stored, and step 8's check at GitHub stays its only check.

*A further installation of the App on another GitHub account ([ADR-2842](../adr/2842-the-hub-acts-through-further-installations-of-its-app.md)).*
The hub then also acts for the repositories of that account; it needs no key, no setting and no restart, and it is independent of the steps above.

1. The owner of the other account installs the App at GitHub for exactly the repositories the hub should reach ("Only select repositories") and notes the installation's ID, the number at the end of the address of its settings page.
2. The ID of the account is `id` in `https://api.github.com/orgs/<login>`.
3. An active admin of the provider's organization sends the choice as it stands (the choices query above) with the whole list of further installations, for example with `agent-platform api PUT /v1/github-identities/<id>/installation --body '{"installation_id": <unchanged>, "account_id": <unchanged>, "further": [{"installation_id": <new>, "account_id": <new>}]}'`.
   The answer shows the choice and the list as the hub keeps them.
4. Check, within five minutes, in the hub's log: `dfx_app.further ok installation_id=<new> account_id=<new> repositories=<count>`; `dfx_app.further refused` names the reason.
   Way back: the same request with the list without that entry; the first installation is untouched either way.

Never:

- change or clear the installation choice of the provider's organization (`PUT /v1/github-identities/{id}/installation` on its company record of the App), and never give that organization a second company record of the App with another choice;
  a missing, different or ambiguous choice refuses every operation of the provider - merges, coordination writes, the approval check and the ledger's reads through it (`DfxAppProvider.verify`);
- retire or let lapse the `owner` hook the main organization's organization webhook or the App's webhook is signed with, and never create another `owner` hook of the main organization without entering its secret in every webhook signed with the older one within 86 400 seconds;
- move the App's webhook to the `app` hook before the production hub runs the code of S5 that hands an `app` hook's deliveries to the pull reader, because before it the `app` hook's copies, among them the `check_run` and `check_suite` actions only the App receives, do not reach the pull reader;
- retire the older `owner` hook by hand before step 3a's check holds;
- retire the `app` hook, or create a second `app` hook of the App, while the App's webhook is signed with it: a second one retires the first after 86 400 seconds;
- change the line of `github_hook_kinds` in `src/agent_hub/features.json` so that the production hub's `GET /v1/config` reports it off after the later step 5 without first undoing step 5, because while the hub reports it off the `app` hook is checked as an `owner` hook of the App's own account and the App's copies for every other account are refused with the reason `owner`;
- remove the doubled deliveries of step 4;
- deactivate the reader App's webhook while O-5 is open.

### 2.5 The ledger of GitHub's deliveries (ADR-2032 S1a and S1c, switches `github_delivery_ledger`, `github_delivery_redelivery`)

While the switch `github_delivery_ledger` of `src/agent_hub/features.json` is on, the job `deliveryledger.compare` compares, every 30 seconds, the list of deliveries of each webhook of a GitHub App the hub holds the key of (the reader App of §2.1, and "DFX Agent" while its provider is verified) with the stored deliveries.
While the switch `github_delivery_redelivery` is on too (S1c), the job asks GitHub to send each missing delivery again, in the pass whose walk ended and with no import of the hook pending (an unfinished walk or a pending import asks nothing), and the gap closes `stored` when the delivery arrives.
With that switch off it asks for nothing: a missing delivery stays an open gap until a person redelivers it from GitHub's "Recent Deliveries" (GitHub does not deliver a failed delivery again by itself), else it closes `expired` after GitHub's three days.
The redelivery is a write at GitHub and is bounded per identity GitHub counts it against: the App's JWT at most 4 a run of the job (8 a minute, below GitHub's 80 a minute) and 240 in the estimated rolling hour.
The estimate counts the hour before's asks as if they were spread evenly, so a real 60 minutes can hold up to 360 at a run every 30 seconds (1.5 x 240) and always fewer than 480 (2 x 240), both below GitHub's 500 an hour per identity.
A gap is asked at most 5 times, after waits of 2 minutes, 15 minutes, 2 hours and 12 hours, and nothing below the budget floor; a burst of 2 000 missing deliveries of an App's webhook therefore takes about 8.3 hours, and more than 2 000 ask for an import instead.
An ask is counted before its request leaves and its answer recorded after; every answer is in `hub.gh_redelivery`, and an ask whose answer was never recorded (a pass that ended between the two) is recorded `unrecorded` by the next pass.
An answer that is the webhook's (`unauthorized`, `forbidden`, `rate_limited`, `server_error`) holds the webhook's asks and spends no ask of the gap.
Amended on 2026-12-31 (#4715): 15 minutes after the fifth ask the job reads the delivery with its content from GitHub (`GET /app/hook/deliveries/{id}`), within the same bounds, and stores it through the route's checks.
A delivery the route would refuse for good closes its gap `settled`; one GitHub says it has no more closes it `expired`, and the reader reads its repository once more.
An answer that cannot be read closes nothing: the hub reads again after an hour, until GitHub's three days end.
The delivery is judged by the hook whose secret signed the App's webhook when GitHub sent it, an `owner` hook today: the one that verified accepted deliveries GitHub lists both before and after it, with none of another hook between them (`hub.gh_hook_health.signing`).
So a gap of a repository of another owner closes `settled` with the reason `owner`, 4 a pass and without anybody's work.
Without that proof, or once the proven hook is retired, nothing is read: the gap counts `no_hook`, the reader reads its repository once more, and the gap is looked at again an hour later until it expires after GitHub's three days.
A gap from before #4715 has a proof only where the walks since then still reach accepted deliveries on both sides of it; the others expire.
`agent_hub_github_delivery_contents_total` counts what the reads came to.
It asks only while GitHub names this hub's public webhook address for the App's webhook (`GET /app/hook/config`, read once an hour); otherwise the route shows `redelivery.address` `foreign_address` and nothing is asked.
A failed read of that address counts as the hour's read and lets nothing be asked until a later read finds this hub's address; the route then shows no `redelivery.address`.
A read that a busy provider (`provider_busy`) or the source's own hold (`throttled`) kept from leaving is no read: nothing is recorded and the next pass reads again.
It needs no setting of its own: it lists and redelivers with the App's JWT, which needs no permission.
Amended on 2026-12-23: decision O-3 is yes for the permissions of the App; the owners' webhooks stay unlisted while the exception from E-62 and KM-36 for that access stays open, until KONZEPT E-62 names it and S1c lists them behind its switch.
`GET /v1/platform/github-mirror` (platform admins) shows each hook with `healthy`, its `reasons`, how far its list was compared (`compared_through`), its open gaps and the newest of them.
Each of those newest gaps shows its asks (`asks`, `ask_at`), and each hook its redelivery state (`redelivery`: `address`, `held_until`).
It also shows the asks of each identity (`budgets`).
While the switch `github_mirror` is on as well, it also shows the mirror's figures (`mirror`: the projector's position, how far it is behind, its outcomes, the open reasons, the differences and the state of a rebuild; ADR-2032 S3a), the same as the textfile's `agent_hub_github_mirror_*`.
Both read the running totals of `hub.gh_total`, moved with their rows; `agent-hub ghmirror totals` (hub environment) counts the rows again in one read-only snapshot, page by page by their keys, prints one JSON line with each drift and exits 1 when there is one.
A drift is a defect of the statement that moved the total: report it with the line the command printed.
A hook's first walk, after the switch is turned on, starts at the hub's newest stored delivery less 10 minutes: deliveries GitHub lists from before that are not compared, also by later walks; if an incident before the switch lost deliveries, they come back through the reader's reconciliation (§2.1), not through the ledger.
The job yields to the App's other uses: below 1 000 remaining points of the App's JWT limit it sends nothing (`error.code` `throttled`), and for "DFX Agent" also while the provider's rate guard admits no request (a low window of the provider's own answers); a rate limit answer to its own request holds only the job.
Amended on 2026-12-26 (#2887): while GitHub's answers name no remaining budget of the App, the job keeps its pace and sends at most 2 040 requests of its own (list pages, reads of the address, redeliveries) in any 60 minutes per App, counted in the hub process.
At that bound it stops like below the floor (`throttled`) and goes on by itself as the hour rolls.

- `agent-hub-github-hook-unhealthy` with the reason `signature`: GitHub signs the webhook's deliveries with a secret no active hook of the hub holds.
  Set the App's webhook secret at GitHub to the secret of the hook the hub issued for it (§ "Hooks" of `03-api.md` section 4.17), then redeliver the refused deliveries from GitHub's "Recent Deliveries" (the route names them); each gap closes when its delivery arrives.
  With the redelivery on, the job asks for the refused deliveries itself once it sees a later delivery accepted, so the redelivery from GitHub's list is needed only for a gap it no longer asks.
- The reason `missing`: deliveries GitHub could not deliver are open (the route names them); it stays until each arrives or is older than GitHub's three days.
  Check that the route answers GitHub (§6, the hub's health), then redeliver them from GitHub's "Recent Deliveries"; the reader's reconciliation (§2.1) keeps the core repositories current meanwhile.
  With the redelivery on, the job asks for them itself within its bounds; after 5 asks it reads the delivery's content instead (`ask_at` is then the time of that read).
  A gap that stays open beyond that has an outcome `no_hook`, `no_answer` or `not_sent` in `agent_hub_github_delivery_contents_total`, or its webhook is held; redeliver it from GitHub's "Recent Deliveries" after the cause is fixed.
  `no_hook` grows by one a gap and hour while no active hook verified accepted deliveries on both sides of it.
  Of a delivery sent after the newest accepted one it ends once the next is accepted by the same hook; of one sent around a change of the webhook's secret from one hook to another it stays.
- `agent-hub-github-redelivery-refused`: GitHub refused a redelivery within the last hour (`refused`, `unauthorized`, `forbidden`, `rate_limited`, `server_error` in `agent_hub_github_redeliveries_total`).
  `refused` is the gap's: it is asked again after its wait (2 minutes, 15 minutes, 2 hours, 12 hours), at most 5 times; read GitHub's answer in `hub.gh_redelivery` (`http_status`).
  The other four are the webhook's: its asks are held (the route's `redelivery.held_until`) until GitHub's `Retry-After` or reset, else 5 minutes doubling with each hold in a row up to an hour, and the gap keeps its asks.
  `unauthorized`: the App's key; `forbidden`: the App may not ask; `rate_limited`: the App's limit; `server_error`: GitHub's own failure.
- `agent-hub-github-redelivery-failing`: a redelivery got no answer of GitHub within the last hour (`no_answer`, `unrecorded`, `not_sent`, `error`).
  `no_answer` counts as an ask of the gap (GitHub may have taken it); `unrecorded`: a pass ended between the ask and its record, the next pass recorded it; `not_sent`: nothing left, the gap's ask taken back; `error`: the step failed in the hub, the comparison went on.
  `not_sent` has five causes: the source's own hold, a provider that is refused or unverified, a provider whose lock another thread holds (`provider_busy`), the pass's deadline (`deadline`) and a reading of the webhook's address that ended during the ask (`address_expired`).
  Another thread holds the provider's lock during a verification or a token mint with its GitHub requests, and briefly during any other use of the provider, such as a kept token's lookup.
  The hub's log `deliveryledger.compare hook=...` names the code of each `no_answer` and `not_sent` and the exception of each `error`; an `unrecorded` ask has no recorded cause beyond the pass that ended.
- The route's `redelivery.address` `foreign_address`: GitHub names another URL for the App's webhook than this hub's public webhook address; nothing is asked for it until it points here again (read once an hour).
- The reason `unstored`: GitHub lists an answer `2XX` for a delivery the hub does not hold (the route answers `2XX` only after the delivery is stored); it counts as missing like a failed delivery, also toward an import.
  Check that the App's webhook URL at GitHub is this hub's route and no other receiver's, then redeliver the deliveries the route names; each gap closes when its delivery arrives.
- The reasons `not_compared` and `list_failed`: the list was not read within 90 seconds; `error.code` of the route names why.
  `hook_missing`: the App has no webhook at GitHub; `rate_limited`: the App's own limit; `throttled`: the job yields to the App's other uses or reached its own bound; `unauthorized`: its key; `cursor_refused`: GitHub refused the walk's cursor twice in one pass.
  `timeout`: GitHub did not answer in time; `unreachable`: GitHub could not be reached; `invalid_answer`: the answer was not GitHub's list, or too large; `unverified`: "DFX Agent"'s provider is not verified.
  `not_compared` on a hook the route does not show means an App the hub is configured for is not compared at all: its provider is refused or unverified, or its installation's setting is incomplete.
- The reason `import`: a walk asked for an import within the last 10 minutes; it clears by itself.
- The reason `budget_unknown` comes only from a hub older than 2026-12-26 (#2887): GitHub's answers named no remaining budget of the App.
  Since then a missing reading makes no hook unhealthy; whether the last pass had one is the column `budget_unknown` of `hub.gh_hook_health`.
- `agent-hub-github-deliveries-lost`: a delivery is gone for good (`expired`: it did not arrive within GitHub's three days) or an import was asked for (`import`: more than 2 000 missing (failed or unstored) in one walk, more than 2 000 refused for a wrong secret once the secret works again, or no complete walk for three days).
  Until the import of package S3 exists, the reader's reconciliation of the core repositories (§2.1) brings their state back; name the hook and the time in the incident.

### 2.6 The relay process (ADR-4674)

The relay carries the data between two devices, so that it takes no time of the hub's main process ([ADR-4674](../adr/4674-data-between-two-devices-passes-a-process-of-its-own.md)).
It is a process of the hub from the same image, started as `python -m agent_hub.relay.server`, with a processor limit of its own.
Its settings are `AGENT_RELAY_ORIGIN` (`wss://<host>`, the same value as the hub's `AGENT_HUB_RELAY_ORIGIN`), `AGENT_RELAY_HUB_KEY` (the public key of the hub's `SIGNING_KEY`, 64 hex digits), `AGENT_RELAY_HOST` (default `0.0.0.0`) and `AGENT_RELAY_PORT` (default 8790).
None of them is a secret; a missing or malformed one ends the start with exit code 2 and the name of the setting.

- Order: start the relay and see `GET /health` answer at its origin, from where the devices connect, then set `AGENT_HUB_RELAY_ORIGIN` at the hub.
- A new `SIGNING_KEY` of the hub needs the new `AGENT_RELAY_HUB_KEY` at the relay in the same step; until then the relay refuses every ticket (`relay.refused`).
- `GET /health` answers `{"status","ends","pairs"}`; the log has `relay.started`, one `relay.closed` with reason, seconds and bytes for each stream, `relay.refused` and `relay.renewal_refused`.
- Release: leave the relay running while the hub is released, so that its streams go on; give it a new image only when `src/agent_hub/relay/` changed or the image needs a security fix.
- A restart ends the open streams, and the devices open them again.
- The hub may be away for about four minutes: the ends renew their tickets every minute, and a stream whose ticket runs out after five minutes ends (`expired`).
- Back to the device sockets: take `AGENT_HUB_RELAY_ORIGIN` from the hub and restart it.

### 2.7 The operations sources (ADR-4755)

The page `/platform/operations/sources` shows how each registered hub environment and the live tests are doing.
All names here are invented; the real ones are entered with the command and never into a file of the repository.

1. A platform operator registers an environment at the hub that shows the page, and the live tests as a source of their own.
   `agent-platform platform source add --kind hub_env --name hub-env-a --origin https://hub-a.example`
   `agent-platform platform source add --kind live_tests --name live-a --interval-seconds 300`
   - An environment without a log store gets `--no-log-store` in addition; the page then has no result of the log access for it.
   - `--interval-seconds` says how often the live tests run, from 60 to 86400, a day without it; a run counts for three intervals, at most 26 hours.
   - Each tested environment is a source of its own.
   - Neither can be changed later: retire the source and register it again under the same name, with a new token.
   - A hub from before these two options refuses them, so release the hub first and register the source then.
2. Each command prints the report token once.
   Put it on the host of that environment into a file only the reporter can read, never into the hub process of that environment or its settings (`AGENT_HUB_*`), a repository or a log.
   It writes the results of this one source and reads nothing, so the rule of section 2 for DEV and STG holds.
3. The hub reads the public health of the environment by itself within a minute; hub, PostgreSQL, tunnel and backup need no reporter.
4. A reporter on the host sends the rest to `POST /v1/ops/reports` with the header `Authorization: Bearer <token>`; every time is UTC with milliseconds.
   - The host every 60 seconds: `{"kind":"host","at":"2026-01-01T00:00:00.000Z","cpu_ratio":0.25,"mem_used_bytes":4,"mem_total_bytes":8,"disk_used_bytes":10,"disk_total_bytes":100}`
   - The log access every 5 minutes, only where the environment has a log store: `{"kind":"log_access","at":"2026-01-01T00:00:00.000Z","ok":true}`
   - The live tests after each run, from the place that runs them:
     `{"kind":"live_tests","environment":"hub-env-a","started_at":"2026-01-01T00:00:00.000Z","ended_at":"2026-01-01T00:05:00.000Z","exit_code":0,"passed":12,"failed":0}`
     It may also name its single tests, at most 200 and the failed ones first: `"tests":[{"name":"signs in","group":"sign-in","result":"passed","duration_ms":1200}]`.
     A hub from before that field answers `400`, or `413` above its limit of 2 KiB; a hub with it answers `413` above 64 KiB.
     After either answer the reporter sends the same report without `tests`; one that does not may be released only after the hub.
5. `200` with `stored` is good, and `superseded` means that the hub has a newer measurement.
   `401` means that the token is wrong or ended, or that the source may not send this kind; the answer does not say which.
6. A token that is lost or read by somebody else: `agent-platform platform source retire <id>`, then register the source again under the same name.

A grey result says that nothing current is known: nothing was reported yet, the last result is too old, or it is not measured there.
The page is down when its own hub is down, so keep the outside monitor of `GET /v1/health`.

<a id="git-mirror"></a>

### 2.8 The Git mirror of the local network

The Git mirror serves the whole commits of `github.checkout`, `github.bundle` and `github.merge_base` ([ADR-4717](../adr/4717-a-git-mirror-in-the-local-network-serves-reads.md)).
It also keeps the commits of sessions that are not pushed yet (the end of this section).
Two settings of the hub's service environment, read at the start of the hub:

- `AGENT_HUB_GIT_MIRROR_ORIGIN`: the mirror's address as the runner devices and the hub reach it, `https://<host>[:<port>]` without a path.
  `http://` is refused while the hub's own public address is `https`, and so is a host of more than 253 characters.
  Without it no ticket is given, no signal is sent and every device reads from GitHub.
- `AGENT_HUB_GIT_MIRROR_REPOS`: further covered repositories, `owner/name` separated by commas.
  The coordinated repositories and the names of `AGENT_HUB_CORE_REPO_ALIASES` are covered without it; it may stay set without an origin.

The mirror checks tickets with the public key of the hub's signing key; after a change of that key it needs the new one.

The mirror's TLS key is the one deliberate exception to "no secret on disk", because that rule concerns long-lived secrets of access:

- It authenticates only the mirror's own name in the local network and grants no access to GitHub or to the hub.
- It lies as `key.pem` in the directory `AGENT_GITMIRROR_TLS_DIR` names in the mirror's VM.
  The service checks the file itself: it ends at its start with exit code 2 and names the reason unless `key.pem` is a plain file and no symlink, belongs to the service's own user or root, and is closed to its group and others (mode 0600).
  A renewed key that fails this check is not taken over, and the log says `the renewed certificate is not taken`.
- That only root can write the directory, and how the key is made, is built by the companion change of the infrastructure repository.
- It is not backed up and never copied: a rebuild of the VM makes a new key and gets a new certificate.
  The rebuild does not revoke the old certificate.
- Whoever holds the key and can pose as the mirror in the local network receives the runners' bearer tickets until the certificate ends, each good at the real mirror for the one repository it names and for at most 330 s (next paragraph).
  Contents cannot be forged that way: the runner takes only objects that have the IDs it asked for.
  After a theft have the old certificate revoked where it was issued, and remove `AGENT_HUB_GIT_MIRROR_ORIGIN` until the mirror has a new name or the old certificate has ended, because the runner does not ask whether a certificate was revoked.

Rollback: remove `AGENT_HUB_GIT_MIRROR_ORIGIN` and restart the hub.
From then on the hub gives no ticket and sends no signal.
A ticket already given is taken by the mirror for up to 330 seconds after it was given, while the clocks agree: the hub signs a read ticket for 300 seconds (`FETCH_S` of `agent_hub.gitmirror.ticket`), and the mirror takes one until 30 seconds after its end, its allowance for a difference between the two clocks (`SKEW_SECONDS` of `agent_gitmirror.ticket`).
The mirror judges the end of a ticket by its own clock, so a mirror whose clock runs behind the hub's takes a ticket longer by exactly that lag.
So wait 330 seconds after the restart, and as much longer as the mirror's clock runs behind (compare `date -u` on the hub's host and in the mirror's VM), before you count on no device reading from the mirror; a read that began before goes on to its end.
Where the wait must not depend on a clock, stop the mirror's service instead: then no ticket is taken at all.
The mirror's service itself runs on and keeps fetching from GitHub until it is stopped.

How to read whether it works:

- **The mirror's metrics** show the age of each repository against GitHub, hits, misses and disk use.
- **The signals of the hub**: `agent_hub_git_mirror_signals_total` with the outcome `sent` or `failed` in `agent_hub.prom`, and at most one log line `gitmirror.signal` a minute.
  A lost signal delays a repository only until the mirror's next comparison with GitHub.
  A repository whose deliveries come from an App's hook alone gets no signal and follows with that comparison.
- **The runner's log**: `runner.github mirror operation_id=... type=... repo=... outcome=... ms=... bytes=...` for every attempt.
  `ms` includes the verification.
- **The stored results** of the three operations: `source` is `mirror` or `github`, and `mirror_fallback` says why GitHub served although the mirror was asked.
- **The durations** of the three operations before and after the setting, by the size of the repository.
  A bundle of a very large history gains nothing, because its verification takes most of a minute.

| `mirror_fallback` | What to look at |
| --- | --- |
| `unreachable` | the mirror's VM, its forwarded port, the packet filter, the name's address |
| `slow` | the load of the mirror's VM; for a bundle also the size of the repository |
| `refused` | the public key at the mirror, the clocks of hub and mirror |
| `miss` | whether the mirror covers the repository, and its access to GitHub |
| `busy` | the mirror's limit of reads at once, or a mirror that just started; for `cause=verification` see below |
| `invalid` | the `cause` in the runner's log line; a certificate shows as `unreachable` |

`busy` with `cause=verification` in the runner's log line comes from the device, not from the mirror: it was checking two bundles already, its bound at once.

**The git data of sessions** ([ADR-5951](../adr/5951-the-git-data-of-a-session-lies-in-the-git-mirror.md)) lies in `.sessions/` of the mirror's data directory, one repository per workgroup and covered repository.

- It cannot be fetched from GitHub again: keep the data volume when you rebuild the VM, and never empty it.
  The mirrored repositories beside it fill themselves again.
- The disk holds unpushed code of every workgroup, readable for whoever reads the volume, so treat a copy of it as such.
- The mirror removes nothing of it.
  With less than 2 GiB free it refuses new commits (`full`), and they wait on the devices.
  The alert `agent-git-mirror-volume-low` fires below 20 % free: grow the volume.
  `gitmirror_session_disk_bytes` shows the bytes per organization and workgroup.
- Whether the sessions' commits arrive shows `runner.github session_mirror operation_id=... session=... repo=... outcome=... kept=... behind=... ms=... bytes=...` in the runner's log, and `session_mirror` in the results of `github.commit` and `github.push`.
  `behind` is how many commits of that session in that repository the mirror did not confirm.

| `reason` | What to look at |
| --- | --- |
| `unreachable`, `slow`, `refused`, `busy` | as above |
| `full` | the free space of the mirror's volume |
| `rejected` | the mirror's log, which names why it refused the pack |
| `large` | nothing: the commit is larger than one push takes, or 1 GiB waits already |
| `unreadable` | the device could not keep or read the commit's objects |
| `invalid` | the release of the mirror: one from before ADR-5951 answers `404` |

- A stolen ticket to write adds commits to one session's data in one repository for at most 330 s and reads nothing; a stolen ticket to read opens one session's commits in one repository as long.
- Whoever can pose as the mirror with its TLS key receives the sessions' packs too.
  The steps after a theft are those above.

## 3. Database and start

1. PostgreSQL database `agent_hub`, schema `hub`, two roles: the owner (migrations) and the writer (hub process;
   append-only tables are protected by grants and triggers).
2. `AGENT_HUB_OWNER_DATABASE=<owner DSN> AGENT_HUB_DATABASE=<writer DSN> agent-hub migrate` – applies new migrations,
   refuses a changed checksum, prints `unchanged` when nothing is new.
   Run before every start of a new release
   ([platform-release.md](platform-release.md)); when it has a pending migration, right after a restore point of the
   database (ADR-618 §1): the way back from a release with a migration restores that point and starts the older
   release.
   Before it,
   `agent-hub migrate --plan --list` (same variables, read-only) prints `plan <applied> <pending>` and the pending
   versions, a late one marked `late`; the release checks that every applied version is in the image and that the
   image's versions are the applied plus the pending ones (sets, not counts; ADR-504 §9).
3. `agent-hub serve` (or `python -m agent_hub`).
   Health: `GET /v1/health` (`{"ok":true,"version":…,"commit":…}`).
   The web client is served from `STATIC_DIR` (`index.html` no-cache, hashed assets immutable).
4. After a release, check that `commit` of `GET /v1/health` is the release commit ([platform-release.md
   §0.1](platform-release.md#01-which-commit-runs)), and compare the build hash on `/security` with the published one.

### 3.1 The mirror process (ADR-4716)

`python -m agent_hub.mirror.server` runs the five jobs a build of merge facts depends on apart from the hub: `ghmirror.project`, `ghmirror.compare`, `deliveryledger.compare`, `pulls.reconcile` and `github_budgets.fold` ([ADR-4716](../adr/4716-the-mirror-runs-in-a-process-of-its-own.md)).
It is no second hub process: it answers no request of the Agent API and sends no reminder, and the rule of §1 stays.

**The service.**

- Image and environment: those of the hub of the same release, unchanged, with the hub's key socket and its textfile directory mounted at the same paths.
  It reads the same settings; two more are its own and optional: `AGENT_MIRROR_HOST` (default `127.0.0.1`) and `AGENT_MIRROR_PORT` (default 8791), the address of its health check alone.
- Command: `python -m agent_hub.mirror.server`, with a processor limit and a memory limit of its own; no published port.
- Health: `GET /health` answers 200 with `status` `active` (it runs the jobs), `standby` (another mirror process runs them) or `waiting` (the one App is not verified yet or was refused; it tries again after 5 minutes, and the hub runs the jobs meanwhile), and 503 when it no longer looks at its duties or a pass is stuck.
- Stop: SIGTERM; it waits up to 20 s for the running passes, so the grace period of the container is 30 s.
- Restart policy: always unless stopped, since it ends itself (exit code 4) when a pass runs beyond its bound.

**Who runs the jobs.**

- The hub runs them itself, on threads and connections of their own, while no mirror process is ready, and gives them up within a second or two when one is.
  When the mirror process ends, however it ends, the hub takes them back by itself.
  So the service may be added, stopped, restarted or removed at any time, and nothing is set for it at the hub.
- `agent_hub_mirror_duty{holder="hub"}` or `{holder="mirror"}` is 1 for the process that runs them now.
  In the database: `SELECT objid, pid FROM pg_locks WHERE locktype = 'advisory' AND classid = 742180116 AND granted`, where key 0 is held by every ready mirror process, the keys 1 to 5 by the process that runs each job, key 999 for a moment by the mirror process that writes its metrics file, and key 1000 by every process that is connected, the hub included.
- A reader holds a shared lock of each reconciliation it has under way, named by the repository and its begin, so a dropped one is repeated only when nobody works on the one that overtook it any more (ADR-4716 section 4).
  Who works on the newest read of a repository: `SELECT l.pid FROM hub.core_repo r JOIN pg_locks l ON (l.classid::bigint << 32 | l.objid::bigint) = hashtextextended('core_repo_reconcile:' || r.id::text || ':' || (extract(epoch FROM r.read_at) * 1000000)::bigint::text, 0) WHERE l.locktype = 'advisory' AND l.mode = 'ShareLock' AND l.granted AND r.id = '<id of hub.core_repo>'`.
  Ending such a session loses no work: the reader goes on and takes the lock again.
  `repositories are read without their locks` or `is read without its lock` in the log means at worst one more list request.
- Each takeover stands in the log of the process: `mirror duty: role=<hub or mirror> took <job>`, and `left` or `gave up` when it ends.
- A second mirror process is a standby: it takes over the moment the first one ends.
  During a release, start the new one before the old one stops.
  Only the one that runs `pulls.reconcile` writes `agent_hub_mirror.prom`, so the file shows the new one within a minute of its takeover, and a minute later when both tried to write at the same moment.
  Each write asks the database first whether the process still has that duty, so one that lost it replaces nothing of the new one.
- `mirror link: <n> of <m> processes named no quota` in the log: another process is connected but did not answer within 2 seconds; this one goes on and learns its quota with the next message.
- **A pass that never ends** ends the mirror process, which starts anew, but not the hub: the hub answers requests and does not end itself for one job.
  While it runs the jobs itself, such a pass holds the duty of that one job, and no mirror process gets it; the other four jobs and all requests go on.
  One of the three `late` or `unfolded` alarms below names the job, with `took <job>` in the hub's log and no `left <job>` since.
  Restart the hub: the pass ends with its process, its transaction is rolled back, and the next holder does the work again.
  This is the case for `ghmirror.compare` and `deliveryledger.compare` as well, whose standstill has no alarm of its own here: `gave up` or `left` missing for one job after a mirror process started is its sign.

**Release order.**

1. Release the hub as always; it runs the jobs itself from its start.
2. Add the service of the same release, or replace it by the one of the new release.
3. Check `status` `active` of its health check and `agent_hub_mirror_duty{holder="mirror"}` 1 within two minutes.

The way back is to stop the service.
A mirror process and a hub of two releases may run side by side for the length of a release, as two hubs do during their switch.

**Its alarms.**

- `agent-hub-mirror-process-gone`: the service ran within the last day and does not now.
  The hub does the work meanwhile, slower under load; read the service's log and start it again.
- `agent-hub-mirror-projector-late`: the projector is behind the stored deliveries.
  Read which process holds the duty and its log for `job ghmirror.project failed`; without an error the process has too little processor time or the database is slow (§7).
- `agent-hub-mirror-reconciliation-late`: the named repository was not reconciled for more than two minutes.
  The log of the process that holds the duty names the failed read; a paused quota or a refused read has an alarm of its own (§2.1).
- `agent-hub-github-reports-unfolded`: reports of the executors wait to be folded.
  Read `job github_budgets.fold` in the same log, and what holds the audit lock: `SELECT pid, state, xact_start, left(query, 80) FROM pg_stat_activity WHERE pid IN (SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND objid = 742180101 AND granted)`.

## 4. Rate limits and many users behind one address

Limits per minute ([03 §1](../spec/03-api.md#1-conventions)), token buckets with one minute of burst:

| Class | Limit | Key |
|---|---|---|
| anonymous (unsigned requests, enrollment, invitation lookup, registration and recovery begin) | 30 | **source** (IPv4 address, IPv6 /64) |
| failed signature checks | 30 | source (IPv4 address, IPv6 /64) |
| browser session | 600 | session key |
| device | 6000 | device key |
| platform root (operator CLI) | 600 | root key |

**Source address.**
Without further settings the source is the TCP peer.
The hub serves plain HTTP and WebAuthn
needs HTTPS, so production always has a TLS reverse proxy in front: set `AGENT_HUB_TRUSTED_PROXIES` to the proxy's
address or network and, if the proxy writes `Forwarded` instead of `X-Forwarded-For`, `AGENT_HUB_FORWARDED_HEADER=forwarded`.
The hub then takes the rightmost untrusted address of that one header (KOR-06; prefix length 0, networks with host
bits and IPv4-mapped networks are refused at start).
**Without these settings behind a proxy, all users share one
anonymous bucket.**
The per-source limits (anonymous, failed signature checks and the 5 recovery begins per hour)
count an IPv4 source by its address and an IPv6 source by its /64 network, like the per-source limit of pairings.
Each class keeps its own bucket store, so many new sources never displace the bucket of a key.

**Idle connections behind a proxy.**
`agent-hub serve` keeps an idle HTTP connection for 120 s (uvicorn's default
would be 5 s).
On every hop the client must close an idle connection before the server does, otherwise a request sent
at that moment is lost (KOR-18).
So the reverse proxy must reuse its upstream connections to the hub for **less than
120 s** (cloudflared `originRequest.keepAliveTimeout`, default 90 s; nginx `keepalive_timeout` of an upstream block,
default 60 s), and its own idle limit towards the clients must stay above the runner's 2 s (edges keep idle
connections for minutes).
**Symptom of a wrong order:** runners log `push_failed reason=hub_unreachable reused=yes`
in bursts, or the proxy reports upstream connections reset by the hub.

**Effect behind NAT:** many users behind one public address (office NAT) still share the anonymous and the
failed-signature bucket of that address.
**Symptom:** `429 rate_limited` with `Retry-After` on sign-in, invitation
acceptance, registration or recovery while signed-in use keeps working.
**Configuration:** the limits themselves are
constants of `agent_hub/http/limits.py` in v1 (no setting); onboarding a team in one room may wait up to a minute.

## 5. Audit and integrity

- `agent-hub audit verify` checks the global audit chain and the newest checkpoint of the hub key (exit 0 ok, 1 broken,
  2 configuration error, 3 database unavailable).
  Run it daily and after every incident or restore.
  After `agent-hub audit prune-reads --apply` ([hub-storage.md](hub-storage.md) §9, ADR-063 §6) it verifies the chain
  from the signed anchor on without a gap and the rows before it as the anchor sealed them, answers `"proof":
  "from_anchor"` with the anchor and says on stderr that the chain before the anchor is provable only up to the anchor;
  an anchor whose signature does not verify fails it.
- The verification an org admin sees (`GET /v1/orgs/{org}/audit/verify`, the web's "Verify chain") is the result the hub's job `audit.verify` stored (ADR-1191): it names the last verified row, the rows not verified yet and the first row that did not verify.
  After a release with migration `20261215151724_audit_verify`, and after a restore, the job first verifies the whole chain in the background, at about 2,500 rows per second (about 80 minutes for 12 million rows, then as long again for its first sweep).
  Until then `unverified` is large, which is no fault.
  A `broken_seq` is an incident like a failed `agent-hub audit verify`.
  After `agent-hub audit prune-reads --apply` the job verifies from the signed anchor on: a cursor of the job that stood before the anchor starts again at it, and the answer says `"proof": "from_anchor"` with the anchor ([hub-storage.md](hub-storage.md) §9).
- **Operator commands run in a container of their own, never in the hub.**
  `agent-hub audit verify` and
  `agent-hub export` read the whole audit chain or a whole organization.
  Run them in a container of their own (a
  one-off container of the hub image with the hub's environment and its own memory limit, at least 512 MiB), never
  with `exec` inside the hub's container and never in the memory of the hub process: there they share the hub's memory
  limit, and an out-of-memory kill ends the live hub.
  `audit verify` runs beside the running hub; the exports of all
  organizations run while the hub is stopped, so that their files show one state of the hub and restore together
  ([export-restore.md](export-restore.md) §2).
  The split form of a backup (`agent-hub export --split`, [export-restore.md](export-restore.md) §1a) runs beside the running hub, because its files come from one snapshot.
  Both commands stream in blocks bounded by bytes, so their memory does
  not grow with the database.
- A broken chain is an incident: stop the hub, keep the database for analysis, restore from the last verified export
  ([export-restore.md](export-restore.md)).

## 6. Faults

| Symptom | Cause | Remedy |
|---|---|---|
| start exits `config_invalid …` | missing or malformed setting | fix the named variable |
| browsers show "inconsistent membership history" (`log_rollback`/`log_fork`) | the hub served an old or forked log | treat as incident; compare heads; do not "fix" logs in the database |
| devices offline in the UI while running | WebSocket blocked, clock skew, `DEVICE_ONLINE_SECONDS` too low | `agent-runner doctor` on the device (hub, clock) |
| `503` with retry under load | audit-lock deadlock, retried once (decisions HUB-06/HUB-10/HUB-12) | transient; repeated: check database load |
| reminders or monitoring values appear twice | more than one hub process | stop the extra process (§1) |
| a route or statement over its maximum | slow statement, lock wait, a held request | §7 |
| alert `agent-hub-start-undecided` | the start of a session is without a decision: the path that should have decided it lost it, or a lock was held | the log lines `first_start.*` and `reschedule.*` name the session and the path; the jobs try again every 5 and 15 s |
| alert `agent-hub-start-unmeasured` | the job `sessions.first_start` has not measured for 2 minutes, so the alert above is blind | the log line `job sessions.first_start failed`; without it a pass hangs or the jobs stand still: restart the hub |
| alert `agent-hub-access-queue-still` | access decisions are due and none is closed | the log line `access.pending_drained`, see below the table |
| alert `agent-hub-coordinator-standstill` | a led pull request stands still by a hub defect (08-monitoring.md) | read the hub's log line of the cause, named below this table |

The alert `agent-hub-coordinator-standstill` comes when the count of a cause stayed above 0 for 5 minutes, not always for the same pull request.
The attention list of the task shows only the late starts, so read the hub's log line of the cause:

- `silent`: `coordinator task=… pull=… step=… waits without a reason`.
- `review_late` and `light_late`: `coordinator task=… pull=…` with that word.
- `step_failed`: `coordinator task=… pull=… failed` with the error; a failure of the whole task reads `coordinator.sweep task=… failed` or `coordinator.step task=… failed`.
  This cause counts every task in the mode `coordinator`, also where the hub does not lead the workgroup.

The line `access.pending_drained` names the held rows and the longest decision of each drain, its waits for locks included.
`more` counts the rows whose second was up and that go on in the next drain: many lines in a row with `more=1` are one row with many sessions.
Without the line no drain ends: look for the work that holds the lock it waits for.
The table `hub.hub_wait` keeps it, also when the log no longer reaches back that far:
`SELECT minute, kind, subject, holder, holder_state, place, waiting, waited_seconds, held_seconds FROM hub.hub_wait ORDER BY seen_at DESC LIMIT 50`.

- `lock`: `holder` is the route, job or worker that held the lock `subject` (`advisory:742180101` is the lock of the audit chain), `held_seconds` how long its transaction had run.
  `idle in transaction` means that it computed or waited elsewhere meanwhile; `place` names where, innermost first.
- `queue`: nothing was closed for `waited_seconds`; `holder` and `place` name the thread that works on the queue, or what the worker did instead.

## 7. Durations of requests and statements (the maximum of each endpoint)

Owner rule of 2026-12-30: every API call of the hub answers within the maximum of its endpoint, 500 ms by default, server-side, from the request received to the response sent, for every request ([ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
The maximum of an endpoint stands in [response-times.csv](../measurements/response-times.csv).
The hub writes its lines on the logger `agent_hub.timing`, on its standard error.

- One line per request (INFO):
  `hub.request method=GET route=/v1/tasks/{task} kind=plain status=200 ms=12.3 max_ms=500 budget=ok statements=4 db_ms=3.1`.
- One line per statement over its maximum (WARNING):
  `hub.statement owner="GET /v1/tasks/{task}" ms=631.0 statement=5f0c2a9e1b7d sql="SELECT ... WHERE id = %s"`.
- `budget` is `over` when `ms` is above `max_ms`, the maximum of the route, and `ok` otherwise.
- The maximum of a statement is the default of 500 ms or, when that is higher, the maximum of its request; a statement of a job has the default.
- A statement's `sql` carries no values: its quoted and numeric constants are `?`, its parameters are not part of it.
- In pipeline mode psycopg gives no duration per statement: a statement queued in a pipeline counts its send under its own shape, and the server's time counts under `sql="PIPELINE WAIT"` (each wait of the connection while a pipeline is on: its sync, the fetch of its results, its exit).

**The alarms** (ADR-1191 section 7; 08-monitoring.md §3.1).

- `agent-hub-request-over-budget`: a route had a request over the maximum of its endpoint in the last 15 minutes.
  B is its worst duration in seconds, E its requests over the maximum in that time; the labels name `method`, `route` and `kind`.
  A stream fires only when its response start is slow and a WebSocket when its accept or close is.
  `POST /v1/me/host/poll` and `POST /v1/device/host/request`, which hold up to 20 s on purpose, have a higher maximum for that reason.
- `agent-hub-statement-over-budget`: a statement of a request ran over its maximum in the last 15 minutes.
  The labels name the `owner` (the request), the `statement` hash and the start of its text (`sql`); B and E as above.
- One alert per route or statement: it stays firing while the route or statement stays over its maximum and clears 15 minutes after the last time.
  Each is a bug of rule E-87, repaired in its own pull request with figures before and after (ADR-1191 section 6); the known ones are listed with their repairs where ADR-1191 section 7 keeps them.
- The statements of jobs and other work of the hub raise no alarm (they are no calls, ADR-1191 section 3); the dashboard shows them.

**The view.**

The dashboard "Agent platform: hub calls over their maximum" (`agent-platform-hub`) lists, for the chosen time range, the routes and statements over their maximum with their count, worst duration, last minute over it and, for a route, its median and 95th percentile.
It reads Prometheus, so it spans hub restarts.

**List the routes over their maximum by hand.**

- From the log: `grep 'hub.request ' | grep 'budget=over'`, then count by `route` and `kind`.
- From Prometheus, the routes with answers over their maximum in the last hour: `sum by (method, route, kind) (increase(agent_hub_requests_over_budget_total[1h])) > 0`.
- Their 99th percentile: `histogram_quantile(0.99, sum by (route, le) (rate(agent_hub_request_duration_seconds_bucket[1h])))`; the median with `0.5`.
- Their maximum: `max_over_time(agent_hub_request_duration_seconds_max[1h])`.

**List the statements over their maximum.**

- From the log: `grep 'hub.statement '`.
- From Prometheus: `sum by (owner, statement) (increase(agent_hub_statements_over_budget_total[1h])) > 0`, joined with `agent_hub_statement_info` on `statement` for the text.

The fields, statuses, owners and what is and is not timed are defined in `agent_hub.http.timing` (module docstring) and pinned by `tests/platform/hub/core/test_timing.py`.

### 7.1 When the hub answers slowly: where the time went

The lines of [08-monitoring.md §3.1](../spec/08-monitoring.md#31-durations-of-hub-requests-and-statements) are written on the hub's standard error, so the container's log and the log egress carry them.
None of them holds a request's content, a path ID, a token, a client address or a query's values.

- `hub.slow`: one line per request over `AGENT_HUB_SLOW_REQUEST_MS` (default 1000 ms), with its statements' time (`db_ms`), its wait for a pool connection (`pool_wait_ms`), its wait for a worker thread (`thread_wait_ms`), its wait for a turn among the device calls that take the audit lock (`turn_wait_ms`) and its outbound calls (`outbound_ms`).
  Example: `hub.slow method=GET route=/v1/health kind=plain status=200 ms=2731.4 db_ms=1.2 statements=2 pool_wait_ms=2702.9 thread_wait_ms=15.0 turn_wait_ms=0.0 outbound_ms=0.0 outbound=0 in_flight=41`.
- `hub.stall` and `hub.stall_end`: the event loop did not answer for longer than the same bound; `stack` names the code the loop's thread was in.
  While the loop is blocked no request ends, so no `hub.request` or `hub.slow` line is written in that time: `hub.stall` is then the only trace.
- `hub.load`: every 10 s while a borrower waits for the pool, work waits for a worker thread, a request has waited longer than the bound or the loop is late, with the counts of the pool, the threads and the database's sessions (`db_lock_waits` for lock waits).
  Example, in one line: `hub.load reason=pool_waiting,threads_queued in_flight=41 oldest_ms=2900.0 oldest="POST /v1/device/outbox" threads_busy=8 threads_queued=23 threads=28 device_threads_busy=8 device_threads_queued=23 report_threads_busy=0 report_threads_queued=0 start_threads_busy=0 start_threads_queued=0`
  `pool_size=18 pool_available=0 pool_waiting=7 pool_max=18 general_pool_size=3 general_pool_available=2 general_pool_waiting=0 general_pool_max=10 http_connections=63`
  `loop_lag_ms=3.1 db_active=10 db_idle_in_transaction=0 db_lock_waits=6 db_oldest_transaction_ms=2810.2`.
  The connections have two lanes and the worker threads four: the device calls (`/v1/device/...`) use `device_threads_*` and `pool_*` (18 connections), every other call and job the general threads and `general_pool_*` (at most 10 connections).
  The outbox push (`POST /v1/device/outbox`), which reports the states of the sessions, has worker threads of its own, `report_threads_*`, and borrows its connections from `pool_*`: it waits for no thread behind the other device calls.
  The registrations of operations (`POST /v1/device/operations`) use the same threads.
  The work starts (`POST /v1/device/work-start`) have worker threads of their own as well, `start_threads_*`, and borrow from `pool_*`: a long queue there means that many starts wait for a VM.
  So a hub process opens at most 28 pooled connections, the live bus's own, and for the lanes of the mirror's jobs at most 8 more with one for their duty (§3.1), 38 in all; a mirror process opens at most 9, two of them during a release 18.
  One connection of the lanes, and one general one while an event's read of a repository is under way, sits idle with the locks of the running reconciliations (§3.1): that is no leak.
  With the database's `max_connections` of 100 (3 reserved) that leaves room for the operator's tools.
- `hub.load reason=heartbeat`: at the start and every 5 minutes otherwise.
  A window without even this line means the process wrote nothing at all; requests that clients gave up on in that window never reached the application.
- `hub.memory`: every 30 s, the job `health.memory_release` gives the memory glibc holds free in the arenas of the hub's threads back to the system (`agent_hub.health.memory`).
  Example: `hub.memory resident_mib=202.1 released_mib=76.6 malloc_in_use_mib=51.6 malloc_free_mib=81.3 ms=3.8 anon_mib=171.4 file_mib=30.7 threads=38 etag_answers=3163 etag_mib=32.0 read_windows=1840 read_ended=0`.
  `resident_mib` is measured after the pass; `malloc_free_mib` still counts the free chunks whose pages the pass gave back, so read the resident figure, not the free one.
  A `resident_mib` that grows with `malloc_in_use_mib` is live data the hub keeps; one that grows while `malloc_in_use_mib` stays flat is memory outside glibc's arenas (Python's own small-object arenas, a C library).
  A large `released_mib` on every pass names a burst of large answers whose memory would otherwise have stayed resident.
  `anon_mib` and `file_mib` split the resident memory: a growth of `anon_mib` is data of the process (arenas, large allocations, stacks), a growth of `file_mib` mapped files.
  `threads` that keeps rising names threads that never end; each holds its stack and, under load, a glibc arena of its own.
  `etag_answers` and `etag_mib` are what the ETag caches of the GitHub clients keep: the holder that grew in production until the container's limit ended the hub every 30 minutes (2026-12-19 to 2026-12-22, pull request #2101); each client keeps at most 32 MiB of answers since and no answer that carries code (comparisons, pull request files, commits with their files, git blobs).
  `etag_mib` is the sum of the four clients that keep answers (the pull reader, the glance and the central builds' two: their head reads and their branch reads); only the pull reader's holds large answers.
  `read_windows` and `read_ended` count the read log's windows (about 2 KiB each; at most 50,000 open ones, the ended ones without a bound while their repeat rows cannot be written); a `read_ended` that stays above 0 or grows means the repeat rows cannot be written: look for `read log:` errors.
  A `resident_mib` that grows while `etag_mib` stays flat names another holder: read the line's other figures before anything else.
- `hub.start`: one line per start of the hub process (`agent_hub.health.restarts`), right after the start.
  Example: `hub.start oom_kill=0 starts_1h=3 starts_24h=37 unclean_24h=36 clean=no` (WARNING).
  It is a WARNING when `oom_kill` is above 0, `clean=no` or `starts_1h` is 3 or more, else INFO.
  `clean=no` means that the process before ended without its orderly shutdown: killed by the kernel for memory, killed after the stop timeout, or the host went down; `first` is the first start the database records.
  Docker starts the container of a process that ended in a new cgroup, so the kill of the hub process itself does not count in `oom_kill`; it shows as `clean=no`.
  `oom_kill` above 0 names a kill of another process of the same container.
  A process killed before the first pass of its job, right after its start, leaves no row; the next start then reads the stop before it as `clean=yes`.
  Tell a kill for memory apart with the kernel log of the host (`journalctl -k | grep -i 'out of memory'`; Docker's `State.OOMKilled` is reset when it restarts the container); the `hub.memory` lines before the gap show the growth.
  The counts are also in `hub_starts` of `GET /v1/platform/fleet` and in `agent_hub.prom`; the alert rule `agent-hub-restarts-unclean` fires while more than one start of the last 24 hours was unclean.
  Read the starts of a period from the database: `SELECT kind, at, clean, oom_kill, commit_sha FROM hub.hub_start WHERE at > now() - interval '24 hours' ORDER BY at`.
- `hub.device_connections`: one line per start, before the hub listens (`agent_hub.device.rehearsal`): how many of the 18 connections of the device calls have the statements of `GET /v1/device/state` prepared.
  Example: `hub.device_connections prepared=7 unprepared=3 failed=0 devices=2 ms=5003 error=-` (WARNING).
  It is a WARNING on an error, when the limit of 5 s was reached, or when one stayed unprepared although there was a device to read; else INFO.
  The hub serves in every case: the first request on an unprepared connection prepares its statements and is slower for it.
  `unprepared` without `failed` is the limit; the start then took about 5 s longer than without the preparation.
  `error` names the class and the SQLSTATE of the first failure: `55P03` is a lock not granted within 10 ms, for example during `agent-hub storage-reclaim`, `57014` a statement over its maximum of 500 ms; another SQLSTATE that repeats is a defect of a statement of the device state.
  While the hub serves, a connection that replaces an expired one is prepared before it is lent, and the hub writes the line for it only when that failed.
  A WARNING with `prepared=0 unprepared=1` is such a connection and no start of the hub; `hub.start` names the starts.
  One that replaces a broken connection, or that a request already waits for, is lent unprepared and not counted, and a request that rolls back drops what was prepared on its connection.
  In these cases the next request that reads the state on that connection prepares its statements.

Reading them for a period in which the health check failed:

- From the container's log: `docker logs --since <start> --until <end> <hub container> 2>&1 | grep -E 'hub\.(slow|stall|load|start) '`.
- From the log store: the hub's stream with the line filter `|~ "hub\\.(slow|stall|load|start) "`, for example through `loki.query` (ADR-775).
- Which one decides: many `pool_wait_ms` and `reason=pool_waiting` point to an exhausted pool, `thread_wait_ms` and `threads_queued` to exhausted worker threads, `db_lock_waits` and a large `db_oldest_transaction_ms` to a lock held by a long transaction, `hub.stall` to work on the event loop itself, and only heartbeats while clients failed to a hop in front of the hub.
