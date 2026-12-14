# ADR-524: Sessions deploy to Cloudflare Pages through the platform's operations `cloudflare.pages_deploy` and `cloudflare.pages_rollback` – the owner's sealed Pages token, released to workgroups and listed projects, used by the device itself

Status: Proposed (2026-12-03); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05,
[E-72](../KONZEPT.md#e-72)): section 3 no longer asks who started the turn; every turn of the owner's task uses the
owner's released Pages token, as it uses the debug sign-in (ADR-110 section 3), and the release to the workgroup and
the list of projects stay the owner's consent.

- [KONZEPT](../KONZEPT.md): [§10 Punkt 3](../KONZEPT.md#k-10-b3), [E-05](../KONZEPT.md#e-05), [E-19](../KONZEPT.md#e-19), [E-31](../KONZEPT.md#e-31), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Web apps on Cloudflare Pages are deployed by the platform, never from a local computer: the owner's Cloudflare API token ("Cloudflare Pages: Edit") as the credential `cloudflare_pages` (token on stdin only, sealed under the owner's `CK`, with the account ID, the owner's list of projects and the release to workgroups);
  the device takes the build output (and the Functions compiled in the VM) from the session's work VM, checks it, uploads it with Cloudflare's Direct Upload, remembers the previous production deployment and smoke-tests the real address; `cloudflare.pages_rollback` is the way back;
  both for every turn of the owner's tasks in a released workgroup (until ADR-636 only for the owner's own instructions), class `merge`, audited as `cloudflare.pages` without the token

## Context
- The owner (2026-12-03, CFP-01), on the release of the DFX app: "wir deployen immer von develop aktuell, wir machen
  das aktuell manuell", and when a local session was about to deploy itself: "mach das nicht selber, auch agent!".
  The
  owner's rule E-50: every credential is stored on agent.dfx.swiss; a credential missing on a device is a defect of the
  platform.
- Until now local sessions ran `npx wrangler@4 pages deploy build --project-name=<project> --branch=main` in the root of
  the app checkout (so that `functions/` went with it), with a token on that computer.
- The platform had no credential kind for Cloudflare and no operation that deploys.
  Execution devices are macOS hosts
  without Node (05-runner.md section 1), and a token must never reach a session or a VM (§10 point 3, ADR-099 §1,
  ADR-110 §1).
- Built before: credential records sealed under the owner's `CK` and the runner's cache (04-crypto.md §4.4), the use of
  a person's credential only for that person's instruction and only in released workgroups (ADR-110 §3), pre-checks
  and executors per area, audit items of the runner through the outbox, the pack tar of `workvm_sync from_vm`.

## Decision

### 1. Operations, executed by the device
Two operation types, both of class `merge` (§7), without dedupe fields (an idempotency key makes a repetition the same
request): `cloudflare.pages_deploy` and `cloudflare.pages_rollback`.
The device opens the token for the one operation,
calls Cloudflare itself and answers the result.
Neither the token nor the account ID nor Cloudflare's upload JWT reaches
a session, a VM, an event, a log line or an audit row.
The runner-device executors that open the Cloudflare token and
deploy move to the central executor of ADR-538 in task 01a2518c-af98-7b51-808d-c693b4c428b2 (ticket number 823).

### 2. The token as a platform credential
- A new credential kind `cloudflare_pages`, one record per user (primary), sealed under the user's `CK`; the hub never
  sees its content (hub migration `0090_cloudflare_pages_credential`: the change notices learn the kind; a `CK`
  rotation carries up to eight records then, nine since ADR-706 adds the kind `telegram_bot`).
  Body (`contracts/credentials/cloudflare_pages.json`): `api_token`
  (printable ASCII), `account_id` (32 hex digits), `projects` (1–50 Pages project names, each once) and the release
  `use {wgs}`.
- Agent tool: `agent-platform credentials set-cloudflare-pages --account <id> [--project <name>]... [--release <wg>]...`
  reads the token from standard input only.
  Without `--project` the stored list stays, without `--release` the stored
  release; a first record without a project is refused (`cloudflare_pages_projects`).
  `credentials list` shows the
  projects and the released workgroups, never the token and not the account; `credentials delete --kind
  cloudflare_pages` removes it.
  The web client knows the kind (lists, checks, rotates, deletes it).
- The token should carry only "Cloudflare Pages: Edit" of the one account; the platform cannot see a token's scope and
  does not need more: every request it makes is one of section 4.

### 3. Who may use it, and for which project (E-31, A15)
As ADR-110 §3, at the pre-check and again at the execution: the session belongs to a task of the token's owner
(`rights_denied` while the owner is not known); who started the turn plays no part ([E-72](../KONZEPT.md#e-72),
ADR-636, which replaces the earlier rule that only the owner's own instruction used the token), so a prompt of any
writer of the task, a typed turn and a continuation of the platform use it alike; the record verifies and opens on the device; its **sealed** release names the session's
workgroup and the owner has explicit `read` or `write` access to it now.
In addition the project must be on the owner's
sealed list `projects` ("Projekte nur aus einer Liste, die der Owner pflegt"; for DFX the owner lists `dfx-app-prd`,
`dfx-app-stg`, `dfx-app-dev`).
Refusals name their remedy (E-05): `rights_denied`, `not_found`, `hub_unreachable`.
Nothing is released or listed by default.

### 4. The deployment
- Parameters: `project`, `branch`, `commit_hash`, `commit_message`, `dir` (the build output in the work VM, relative to
  `/workspace`, as `wrangler pages deploy <dir>` reads it), optional `functions`, `digest` and `smoke_path`.
- Pages Functions: the session compiles them in its work VM with `npx wrangler@4 pages functions build functions
  --outfile <functions>/_worker.bundle --output-config-path <functions>/functions-filepath-routing-config.json
  --output-routes-path <functions>/_routes.json --build-output-directory <dir>`.
  That needs no token, and the bundle is
  exactly the `_worker.bundle` that `wrangler pages deploy` uploads (wrangler's `pages functions build` with `--outfile`
  writes `createUploadWorkerBundleContents`).
  So the device needs no Node, no esbuild and no wrangler.
- The device packs `dir` and `functions` with the work VM helper (`workvm-job pack`, the archive of `workvm_sync
  from_vm`, checked the same way) and checks them: a pack that left anything out (a link, `.git`, a git-ignored or
  protected entry) is refused - the session copies the output to a plain directory such as `/workspace/deploy/build`; a
  wrangler configuration (`wrangler.toml`, `wrangler.json`, `wrangler.jsonc`, `.wrangler`) is refused, because it would
  set bindings, variables or the compatibility date, which the platform does not deploy; so is a `_worker.js` in `dir`
  and anything in `functions` beside the three outputs of the build.
  Cloudflare's limits (20 000 files, 25 MiB each)
  hold, and a pack of one directory is at most 512 MiB in at most 100 000 entries, the limits of `workvm_sync
  from_vm`: the helper refuses a larger directory with its own exit code (`workvm-job` version 3), which the device
  answers `params_invalid` naming the limits; a directory that cannot be packed is `not_found` (on an older work image
  also a too large one, and the message names the limits as well).
  `digest`, the SHA-256 over every file's path and SHA-256, is answered and audited and, when the session names
  it, must match.
- Upload (wrangler's Direct Upload): the project (production branch, current production deployment), an upload token,
  `check-missing`, the missing assets in buckets, `upsert-hashes`, then the deployment as `multipart/form-data` (also
  for a site of assets alone) with the manifest, branch, commit hash, commit message, `commit_dirty: false`,
  `_headers`, `_redirects`, the bundle, its routing config and `_routes.json` (the build's own one before the generated
  one).
  The asset key is wrangler's `hashFile`, BLAKE3 of the
  base64 text and the extension; the runner computes BLAKE3 in plain Python (no new dependency; the module `blake3` is
  used when installed).
  The device then reads the deployment until its stage `deploy` succeeded or failed.
- The way back is remembered: the result names `previous_deployment_id`, the production deployment before this one, and
  the audit row keeps it.
- Smoke test against the real address: production at the project's first custom domain (else its `pages.dev`
  subdomain), a preview at its branch alias.
  `/` must answer 2xx, and a probe file must have the deployed content: the
  session's `smoke_path`, else the first non-HTML file Cloudflare did not hold before (a file only this deployment
  serves) whose path the answer can name (at most 1024 characters, the `maxLength` of `smoke.probe`), with a query
  that bypasses caches; 12 tries 5 s apart.
  The site is the session's, so the device follows a redirect only to
  `https` on the same host (at most 3), reads at most 5 MiB of a body and ends each try after 30 s: a deployed site
  cannot make the device reach its own network or hang it.
  A failed smoke test does not fail the operation - the
  deployment exists - the answer says so and the session rolls back.
- Result: `{project, branch, environment, deployment_id, url, address, previous_deployment_id, files, uploaded, bytes,
  digest, functions, smoke}`.

### 5. The way back
`cloudflare.pages_rollback {project, deployment_id}`: `POST .../deployments/{id}/rollback`, production serves that
earlier deployment again; the result names it, the one before it and the smoke test of `/`.

### 6. Refusals and audit
- Cloudflare's `400` is `params_invalid` with its message; an unknown project or deployment `not_found`; `401`/`403`
  `upstream_error` naming the token's permission - except at the asset requests, which use the upload JWT: it lives a
  few minutes, so the device asks for a new one before it expires and once more after a `401`/`403`, and a second
  refusal is a retryable `upstream_error` naming the upload token.
  `429`/`5xx`, no answer or a timeout are retryable
  **only before the create request leaves the device** (or when its connection was never made, or for a `429`) - a
  lost answer may hide a deployment Cloudflare made, and a retry would deploy twice and lose the way back; the message
  says to check the project's deployments first (the rollback request likewise).
  A successful answer to that request
  without a readable deployment counts as a lost answer, and so does a runner that stopped while the operation ran:
  the pipeline ends such an operation `timeout` without a retry and with the same advice (`INTERRUPTED_ACTIONS`), and
  it has no audit row.
  A deployment whose stage failed names the production deployment that still serves; one that did
  not finish in time says that it may still go live and names the way back.
  A message passes only as printable ASCII, bounded,
  with the token, the account and the upload JWT replaced by `[hidden]`.
- The check of §3 is one helper with `dfx.debug` (`agent_runner.credentials.released`): opening the owner's released
  record and refusing with the kind's own texts, and passing a message of the outside service on without secrets.
- Every attempt that passed the access check writes the audit item `cloudflare.pages` (target kind `credential`,
  target the token's record): `{operation_id, owner_id, kind: deploy|rollback, project, commit_hash, deployment_id,
  previous_deployment_id, digest, smoke, result}` - who (the owner, whose instruction it was), which project, which
  commit, which deployment; never the token or the account.
  The branch is not in the row: the audit chain takes no
  free text, and the commit names the build.

### 7. Rights profiles
Both types are of class `merge`: releasing to production belongs with merging, not with development.
The built-in
role `merge` and sessions without a profile may request them; `development`, `review`, `security` and `read_only` may
not (`rights_denied`, ADR-094 §3).

## Consequences
- Releases of the web apps run from agent sessions on any device of the platform; no computer keeps a Cloudflare
  token.
  The hub learns that a user keeps a Pages token (kind and version) and, from the audit, when which project was
  deployed with which commit.
- Cloudflare attributes every deployment to the owner's token, as it did with wrangler on the owner's computer.
- A deployment is as good as the build the session made in its VM: the platform checks form and completeness, not the
  content.
  The smoke test only shows that the new build is live and `/` answers.
- Not part of this decision: a settings section of the web client to store the token (the agent tool stores it), the
  release of the token to other people's tasks (it would need the hub's release mirror of ADR-099 §3), Pages project
  settings (bindings, variables, domains) and the deployment of Workers.

## Alternatives considered
- `wrangler pages deploy` on the device: the devices are macOS hosts without Node; installing Node and wrangler on
  every device would add a runtime the runner does not otherwise need, and wrangler reads a configuration from the
  directory it runs in (which the session controls).
- `wrangler` in the work VM with the token injected: the token would sit in a VM (§10 point 3).
- A fresh VM per deployment with the token: still a VM with the token, and its Node toolchain would run the session's
  files.
- Compiling Functions on the device: needs esbuild; the compiled bundle from the VM is what wrangler uploads anyway.
- The project list in a hub setting: the owner keeps it with the token, sealed, where a device reads it with the token
  anyway; no hub route and no migration beyond the kind are needed.

## Deviation from DESIGN.md
None.
