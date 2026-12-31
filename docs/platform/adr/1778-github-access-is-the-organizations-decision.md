# ADR-1778: GitHub access is the organization's decision, and DEV and STG never hold real DFX access

Status: Accepted (2026-12-19, owner decisions); the hub resolves every GitHub path through the organization's own installation and scope from this pull request on.
Amended on 2026-12-19 by the owner's clarification carried out in #1783: the merge path admits a repository by the organization's kept and coordinated scope, not by a hardcoded list (section 6).
Amended on 2026-12-21 (owner decision on D-1 of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md), [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6): the coordinator's comment and label `ci` are written only for the task's organization and only in its scope (`Coordination.permits`, section 2).
That scope is the one the merge executor reads; the coordinator reads nothing at GitHub itself.
Amended on 2026-12-26 by [ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md): on the one App, the scope's GitHub side is what the chosen installation and the organization's further installations reach together.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the scope stays the bound of what the hub reads for the organization; every access for a task or a workgroup also needs the repository's assignment to that workgroup, which the hub holds and checks itself.
The refusal without disclosure (section 1.5) holds for it too.

- [KONZEPT](../KONZEPT.md): [E-29](../KONZEPT.md#e-29), [E-64](../KONZEPT.md#e-64), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Whether the hub reads or writes a repository is decided by the organization's own GitHub installation and its own configuration on that hub, never by repository code, an environment name or a host name.
  The trusted hub resolves, per organization, the installation it holds and the repositories that installation reaches as GitHub reports them and the organization lists, and every GitHub path checks the organization it acts for.
  A credential is loaded only on the exact hub, for the organization, at the API and with the key its provisioning record names.
  DEV and STG are isolated by configuration: their own organizations and their own test installation or GitHub double, never a real DFX credential.

(Numbered after its pull request, `adr/README.md`.)

## Owner decisions of 2026-12-19

1. Access to a repository is a decision of the organization, never of repository code.
   The hub uses the organization-owned GitHub connection and its authorized repository scope, with the workgroup restrictions and user permissions that apply, and enforces it itself.
   No hardcoded DFX repository list, tenant or organization name and no host-based blanket ban is an authorization decision; core repository lists describe inventory only.
2. Every feature and job keeps working in every environment (DEV, STG, PRD, local); no job returns early because of its environment.
3. DEV and STG never receive real DFX access or credentials: they are isolated by separate organization configuration and identities (their own organizations, their own test installation or none) and by authorized test fixtures on synthetic data; no credential is shared across environments.
4. Fail-closed protections stay until the isolation is verified: a hub that holds no installation for an organization reads and writes nothing for it, a credential not provisioned for this hub and organization is never loaded, and misconfiguration fails closed; other organizations are not denied wholesale.

This replaces the first version of this ADR in the same pull request, which keyed every GitHub path on the environment `prd` and refused GitHub's hosts outside it.

## Context

- The hub holds one organization-owned GitHub installation today: the App of `AGENT_HUB_GITHUB_APP_*` ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 2), provisioned for the organization `AGENT_HUB_CORE_REPOS_ORG` (section 1).
- `pulls.sync` writes rows of `hub.core_repo` for that organization from `core_repos.json` and the organization's overview setting; those rows say what the organization lists, but the file is the repository's inventory, so the rows alone are no authorization.
- GitHub itself knows which repositories the organization's installation reaches (`GET /installation/repositories`): that is the organization's own decision at GitHub.
- The hub reaches GitHub on these paths of its own: the pull reader and everything it carries (the facts of auto-merge, the merge assessment's inputs, the coordinator's carry-over and scope), the central builds' head reads, the glance's stage checks and the merge executor's writer ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md)).
  The orchestration's live writer ([ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)) has no production wiring yet.

## Decision

### 1. The organization's installation and scope (`agent_hub.github_access`)

1. **Installation**: `installation_for(config, org)` answers the installation the hub holds for organization `org`, and None for every other organization.
   Today a hub reads with at most one installation, for `AGENT_HUB_CORE_REPOS_ORG`: the one the organization chose for the one App of DFX Agent (`AGENT_HUB_DFX_APP_*`, its role `reader`, #1765), else the reader App of `AGENT_HUB_GITHUB_APP_*` at the API its record names (section 3); the start refuses both at once.
   On the one App the scope's GitHub side is what the provider reads of its installation (`installed_repositories`), and the client is `dfx_app.scoped_reader.ScopedReaderApp`, which refuses a read outside the scope as the reader App's client does; `github_access.client_for` makes either, and `pulls.reader.app_of`, the glance and the central builds take it there.
2. **Scope**: the intersection of what the installation reaches as GitHub reports it and what the organization lists.
   `InstalledRepositories` reads `GET /installation/repositories` with a token that may read metadata only, at most every 300 seconds and at most 1,000 repositories, outside every request and transaction, and keeps the answer in the process (a failed read keeps the last answer; before the first answer the scope is empty).
   `Scope.refresh(connection)` reads the organization's listed rows of `hub.core_repo` in one statement keyed by `org_id` (index `core_repo_org`) at the start of a job's pass ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
   A name of `core_repos.json`, the reader's inventory, which grants nothing by itself, is in no scope unless the installation reaches it and the organization lists it.
3. **The organization of every call**: `Scope.permits(org, repo)` holds only for the installation's organization; every path checks the organization it acts for before it calls (section 2).
4. **Scoped client**: `client_of(context)` builds the installation's App client with the scope as its predicate (`GitHubApp(scope=...)`); a REST path `/repos/{owner}/{name}/...` or a GraphQL query whose `owner` and `name` lie outside the scope, or a call that names no repository, is refused `not_found (404)` before a token is asked or a request is sent.
   No other module of the hub constructs `GitHubApp` (a test holds that); the unscoped `pulls.github_app.from_environ` is removed.
   Its token is narrowed to exactly the reads of the one App's `pulls.read` (`READ_PERMISSIONS`), never the installation's own permissions, so a `writer=yes` installation lends the reader no token that can write.
   The answer is checked by the one rule of section 5 (`_minted`, an expiry more than 300 seconds away included), else no read is sent and nothing is kept (`invalid_answer` with `token_not_as_asked`).
5. **Refusal without disclosure**: a repository outside the scope, one of another organization and one that exists nowhere get the same code, status and text, so no answer reveals whether a repository exists.

### 2. Every GitHub path of the hub and its organization

| Path | Organization checked |
| --- | --- |
| Pull reader `pulls.reader` | the row's `org_id` |
| Auto-merge facts, merge inputs | the reader's permitted rows |
| Coordinator carry-over and scope | the task's `org_id` |
| Central builds `centralbuilds.jobs` | the rule's task's `org_id` |
| Glance stages `glance.check` | the pull's `org_id` |
| Skipped tests `pulls.skips` | the row's `org_id`, also for a public archive |
| Merge writer `merging.github_writer` | the request's `org` |
| Coordinator writes `coordinator.writes` | the task's `org_id`, in its scope |
| Device build orders | only heads read in scope |
| Orchestration live writer `prflow.live` | not wired here; see section 6 |

- The reader reads only the listed rows of the installation's organization that its scope covers; every other row, of the same or another organization, shows `not_configured`.
- The coordinator's `TASK_PULL` joins a task only to the core pull requests of a repository its own organization lists (`r.org_id = t.org_id`), and `judge_due` reads only for a task whose organization's installation covers the repository.
- The central builds read a rule's head only when the organization of the rule's task (`TASK_ORGS`, one statement keyed by the task's primary key per pass) holds the installation and its scope covers the repository; any other rule reads exactly what a repository outside the scope reads.
- The merge writer refuses a request of another organization or outside the known scope before any token is asked: the merge `refused` with `not_found`, a read and a dequeue `WriterError` `not_found`; the executor then ends the request `refused` (`not_found`), also one waiting in the merge queue, so it never again takes a place of a pass.
- Before GitHub has answered once which repositories the installation reaches (`Scope.known`), nothing is refused: the writer raises `scope_unknown`, and the executor puts the request back without an attempt (`writer_unavailable`, or still `unclear` or `read_failed` where it waited with that) or, for one in the merge queue, leaves it waiting behind the others.
  A failed read of the installation is no answer and is tried again after 30 seconds.
- The person's merge grant in the request's workgroup ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 1) still applies on top: a grant of one workgroup covers no request of another, a person without a grant none.

### 3. Credentials bound to their hub (`AGENT_HUB_GITHUB_APP_PROVISIONED`)

1. A credential carries its provisioning record `origin=<hub public origin>;org=<organization ID>;key=<SHA-256 of the DER public key of the App key>;api=<API origin>;writer=<yes|no>`, written by the operator who provisions it for exactly one hub.
2. The containment of [ADR-1759](1759-one-github-app-for-dfx-agent.md) section 0 holds first: outside the production hub the settings of real credentials, the reader's `AGENT_HUB_GITHUB_APP_*` included, are never read, also not checked; on the production hub the reader's own form check runs as before.
   `load_config` then loads the credential only when `origin` is this hub's `AGENT_HUB_PUBLIC_URL` origin, `org` its `AGENT_HUB_CORE_REPOS_ORG`, `api` its `AGENT_HUB_GITHUB_API_URL` and `key` the key it holds.
   `AGENT_HUB_GITHUB_API_URL` has no default: with a credential set and the setting unset nothing is loaded.
3. No environment class decides it: a host the record does not name loads no credential, also a host the feature switches count as `prd` because it has no `dev-` or `stg-` prefix.
4. Otherwise the credential is never loaded and the hub keeps running: `HubConfig.github_refused` names the reason, and the start writes one line `agent-hub: github.credential_not_loaded environment=<env> reason=<reason>`, never a value.
   The reasons are `provisioning_missing`, `provisioning_invalid`, `other_origin`, `no_organization`, `other_organization`, `api_missing`, `other_api` and `other_key`.
5. A record of another hub, organization or API does not even parse the key; a malformed credential of a matching record stops the start as before ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 2).
6. **What the record guards**: a credential copied or configured by mistake - a production credential with its record on a DEV or STG host, a record of another hub, organization, key or API - loads nothing.
   The record is not signed: a person who can set the hub's environment can also write a record that matches it, so it does not stop a deliberate forgery by such a person; that needs a record signed with a key the hub cannot write, which this change does not build.

### 4. The runner (`agent_runner.hub_binding`)

- The runner decides no access of its own: it acts only on the repositories and with the credentials its hub hands it, under the organization's scope and the task's workgroup ([E-64](../KONZEPT.md#e-64)).
- A device whose identity is enrolled to a hub of one environment while its configuration names a hub of another (a production-looking `AGENT_RUNNER_HUB_URL` on a device enrolled to a DEV hub, or the reverse) is misconfigured.
  Every request of its `GitHubClient` is then refused before it is sent (`rights_denied`, `hub_mismatch`), and so are the external build's `git ls-remote` and `git fetch` (`source_not_allowed`).
- No host is refused as such: a DEV or STG device talks to the GitHub its hub's organizations configured, a test account or the double.

### 5. DEV and STG, and the merge executor's token source

- A DEV or STG hub has its own organizations, its own `AGENT_HUB_CORE_REPOS_ORG` and its own installation of a test GitHub account or of the GitHub double (`agent_doubles.github`) on synthetic data, or none.
- The double serves that installation: `agent_doubles.github.hubseed` writes its seed, an App with the public key of a key pair generated for that hub, installed for a synthetic account on synthetic repositories with `contents` and `pull_requests` at write.
  The double answers the installation's repositories, the hub reader's queries `Reconcile` and `Pull`, the token exchange narrowed to one repository and the merge.
- The merge executor has exactly one token source, chosen by configuration and never by what an App reports about itself (`merging.jobs.source_of`), and its scope is always that of the installation that acts:
  - the shared credential provider of ADR-1759 (`context.github_tokens`, `dfx_app.tokens.HubTokens`, its key from #1770's secrets socket) when the hub's start put it in place; then nothing else is used.
    It needs `AGENT_HUB_DFX_APP_*` and `AGENT_HUB_CORE_REPOS_ORG`, and nothing of the reader App: no `AGENT_HUB_GITHUB_APP_*`, provisioning record or `AGENT_HUB_GITHUB_API_URL`.
    Its scope is what the installation the organization chose reaches as GitHub reports it to the provider (`DfxAppProvider.installed_repositories`, a token that may read metadata only, used for that read alone), intersected with what `AGENT_HUB_CORE_REPOS_ORG` lists; the reader App's installation neither widens nor narrows it;
  - else the organization's own installation of the reader App (`github_access.InstallationTokens`, a token of one repository and the asked permissions), only when its provisioning record says `writer=yes`, the operator's decision; its scope is that installation's.
    Every installation token the hub exchanges follows one rule, the shared provider's: it is used only when GitHub's answer is an installation token (`ghs_`), exactly the asked permissions, an `expires_at` more than 300 seconds away and, for a token of one repository, the selection `selected` of exactly that repository.
    That holds on every path: the provider's `_token` and `installed_repositories` (`RENEW_MARGIN_SECONDS`), and through `github_access._minted` (`TOKEN_EXPIRY_MARGIN`) `InstalledRepositories`, the writer's `InstallationTokens` and the reader App's client of section 1.
    Otherwise nothing is sent with the token and nothing is kept: both reads of the installation's repositories return no answer (the scope stays unknown), the writer is refused `scope_refused`, the reader App's client `invalid_answer` with `token_not_as_asked`.
    The writer keeps a token at most 1,800 seconds and only until 300 seconds before its expiry; then it exchanges again.
- Whatever the chosen path lacks fails closed: a `github_tokens` that is no provider, a provider without `AGENT_HUB_CORE_REPOS_ORG` or without the read of its installation, no source at all, or an installation without `writer=yes` wires no writer.
  With `merge_executor` on, the start then writes once `merging.writer_not_wired reason=<provider_invalid|provider_no_organization|provider_no_scope|no_token_source|not_writer>`, never a value.
- The writer reads the acting installation's repositories in the executor's job, outside every request and transaction, at most every 300 seconds (30 after a failed read), and the organization's list once per pass (section 1).
- PRD's record of its read-only reader App says `writer=no`, so PRD's executor writes only through the shared provider, as before.
- The auto-merge hand-over (`app._merging_started`) follows the same decision: it hands auto-merge orders to the executor exactly when `source_of` names a token source (and the switches and the workgroups' kept constraints hold, ADR-1316 D-7); otherwise they stay with the device.
  Status note of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device merges any more, so otherwise the links wait `executor_unavailable` instead.
  Per #1751 it hands over only the organizations that same source can give a writer's token for now (`merging.jobs.writable_of`): the shared provider's own `organizations`, or the organization of the installation with `writer=yes`.
- While the containment of ADR-1759 section 0 holds, a DEV or STG hub leaves the reader's settings unread, so the installation on the double is not loaded there yet; lifting or narrowing the containment is a reviewed change of its own once the isolation is verified (ADR-1759 section 0), and then the provisioning record of section 3 decides.
- Every feature and job runs the same code there; without an installation it reads and writes nothing for any organization and keeps running.

### 6. Not changed here, owned elsewhere

- The orchestration's live writer and its environment list of #1780 (`prflow.jobs`, `prflow.live.LIVE_ENVIRONMENTS`) are reworked by #1793 to write only through the writer registered for the intent's own organization; this pull request no longer touches `prflow`.
- Which repositories the hub merges is the merge path's own scope of #1783 ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 1): a merge request is admitted only for a repository the hub keeps for the requesting organization, listed and coordinated (`merging.requests.PULL`).
  A merge grant is a person's permission for any repository of the form `owner/name`, used only within that scope; migration `20261219110644_merge_repo_scope` checks only the name's form, and no list in the code or the schema decides.
  The owner's clarification of 2026-12-19 is the decision this section first left open: a hardcoded repository list is no authorization decision, and the fail-closed refusal stays, enforced by the organization's kept and coordinated scope; this pull request does not change that scope, and the writer's organization and scope checks apply on top of it.
- The shared credential provider of the one App ([ADR-1759](1759-one-github-app-for-dfx-agent.md), on develop with #1759 and #1770) keeps its own organization binding (the installation and account the organization chose in its company record), its production check by origin (section 0 there) and its key delivery over the secrets socket; this pull request changes none of them.
  It adds only the read of what the chosen installation reaches (`installed_repositories`), which the merge writer intersects with the organization's list (section 5); the provisioning record of section 3 binds the reader App's credential, not the provider's.

### 7. Tests

`tests/platform/hub/test_github_access.py`, `tests/platform/hub/pulls/test_pull_config.py`, `tests/platform/hub/coordinator/test_carry.py` and `tests/platform/runner/test_hub_binding.py` run the same code under different organization permissions on synthetic data only: invented organizations, repositories and hosts, generated keys, the pull reader's GitHub double behind a mock transport.
`tests/platform/hub/test_github_double_e2e.py` runs the networked double seeded by `hubseed`: the installation's repositories, the same reader and the executor's writer on the organization's own token source read and merge in DEV, STG, PRD and local; without `writer=yes` no writer is wired, and with the shared provider the installation is never the token source.
`tests/platform/hub/merging/test_writer_scope.py` wires the shared provider (`HubTokens` on the inert double of `dfx_app/support.py`) without any reader setting.
There a repository its installation reaches and the organization lists merges, also one the reader's installation does not reach.
One listed but not reached, one reached but not listed and one of another organization are refused `not_found` before a token, and an unanswered read leaves the scope unknown (`scope_unknown`).
`tests/platform/hub/dfx_app/test_installed.py` covers the provider's read, and `tests/platform/hub/automerge/test_executor_handover.py` the hand-over and the start's line per reason.
They cover the intersection of installation and list, organization A on its scope, A outside it, and organization B on A's repositories on the reader, the central builds and the coordinator.
They cover a workgroup restriction and a person without a grant, a hub without an installation, and every misconfiguration of section 3: another origin, a copied production record, a forged origin, a missing or wrong API.
They cover the device's hub mismatch, no request to any other host, and the scope's statement within 100 ms on every run.

### 8. Operator steps

1. Remove every real DFX credential from the DEV and STG hosts and devices.
2. Provision each hub's installation for its own organization: set `AGENT_HUB_GITHUB_APP_*`, `AGENT_HUB_CORE_REPOS_ORG`, `AGENT_HUB_GITHUB_API_URL` and `AGENT_HUB_GITHUB_APP_PROVISIONED` together (runbook [hub-operation.md](../runbooks/hub-operation.md) section 2.1).
3. On DEV and STG use a test GitHub account's App or the double, and the DEV or STG organization's own ID (runbook section 2.3).
4. After each deploy, check the start log: no line `github.credential_not_loaded` where an installation is expected, and that line where none is.

### 9. Proposed amendment (#1890, for the owner's review): a head read installation of the same App

Status: proposed, not an owner decision; behind the switch `head_read_installation` (`src/agent_hub/features.json`).
It changes the one-installation reading of section 1.1 and of [ADR-1759](1759-one-github-app-for-dfx-agent.md) section 1 for one read only, so it takes effect only once the owner accepts it and a reviewed change switches it on.
Part of that decision: an admin can name any installation of the App on any account, and the hub verifies the App and the account's ID at GitHub but cannot verify that the organization controls that account.

- **Why**: a central image build may take its recipe from a repository of a second GitHub account on which the same existing App is installed.
  The organization lists the repository, but the hub reads with exactly the installation it chose, so the head read of such a rule is refused (`not_found`), while the executor of the build already finds the repository's installation itself (`agent_runner.central.buildrun.AppReads`, its own key from its socket).
- **The organization's explicit authorization**: an active admin of the organization names, on its company record that holds the App, one more installation of that App and the ID of the GitHub account it is on.
  It is the route `PUT /v1/github-identities/{id}/head-read-installation`, the columns `head_read_installation_id` and `head_read_account_id` of `hub.github_app` (migration `20261221090532_github_app_head_read_installation`) and the audit `github.head_read_installation`.
  It is refused for the record's own chosen installation or account, needs the same rights as the choice of section 1 of ADR-1759 and leaves that choice, the operator's setting `AGENT_HUB_DFX_APP_INSTALLATION_ID` and every other operation as they are; two records with different authorizations are ambiguous and authorize nothing.
- **Verification in the background**: the job `dfx_app.verify` checks it after the provider's own verification passed (`DfxAppProvider.verify_head_read`).
  GitHub must name the installation as one of this App on exactly the authorized account (by its ID, of type Organization), not suspended, granting the one operation `heads.read` (metadata and contents at read, `dfx_app.json`).
  The job then reads the repositories the account's owners selected for it, with a token of metadata at read.
  No other key, App, credential or user token is used: the provider's own key signs for both installations of the same App.
- **One read, at use**: the job `centralbuilds.loop` reads a rule's branch head through it (`dfx_app.reader_app.HeadReaderApp`, nothing but `GET /repos/{owner}/{name}/branches/{branch}`) only when the repository is outside the scope of section 1 and all of these hold in that pass:
  - the rule's task belongs to the organization of the provider (no other organization, `cross_tenant`);
  - the organization's current overview setting names the repository and its current authorization names exactly the verified installation and account (`centralbuilds.jobs.head_allowed`, two keyed statements read in the pass);
    so a repository taken off the setting and a withdrawn authorization read nothing from the next pass on, also while the projected list `hub.core_repo` lags the setting (its sync job, #1889);
  - the projected list lists it (`Scope.lists`), so a name not yet projected is not read either;
  - GitHub reports the repository for that installation, on its account.
  A token is minted per read for exactly that repository and `heads.read`, with the echo checks of section 1.4.
- **Revocation and failure**: a withdrawn authorization, a removed record, another App on the record, any mismatch at GitHub, a refusal of the provider's own binding and a verification older than 600 seconds end it and drop its tokens; a client made before is refused as well.
  A refusal of the provider's own binding while the head read installation is checked at GitHub drops the result of that check.
  Every such refusal leaves the provider's own installation and its users untouched.
  Its requests have a rate guard of their own from the first check on (`DfxAppProvider.guard_of`), so its budget never holds or releases the hub's readers (review of #3241).
- **Not changed**: the pull reader, the coordinator, the glance and the merge writer read and write only through the installation of section 1; the reader App of ADR-1137 has no head read installation; no write, merge or coordination permission is added, no grant is changed, and DEV and STG stay contained by ADR-1759 section 0.
- **Tests**:
  - `tests/platform/hub/dfx_app/test_head_read.py`: two accounts of the same App on synthetic doubles - the confirmed read, the primary unchanged, every refusal, revocation, staleness, the switch, the choice of the client at use;
  - `tests/platform/hub/github/test_head_read_installation.py`: the route, the binding, the wait table's check and the at-use decision on the real database;
  - `tests/platform/hub/github/test_head_read_installation_timing.py` and `test_head_read_installation_lock_timing.py`: ADR-1191 at volume and under a held audit lock ([V59](../hub-call-inventory/V59.md)).
- **ADR-1191**: the route's own row and its write log rows take the route-specific way of `agent_hub.audit.readwait` (#1889, extended by exactly this route, migration `20261221113000_audit_wait_head_read`), so no request of it waits for a holder of the global audit lock; [V59](../hub-call-inventory/V59.md) keeps its figures until a run of CI measures the route within the bound.

## Consequences

- PRD's reader, builds and glance read through the one App when `AGENT_HUB_DFX_APP_*` is set (#1765), in the scope of the installation the organization chose; with the reader App of `AGENT_HUB_GITHUB_APP_*` instead they read once its record and `AGENT_HUB_GITHUB_API_URL` are set, and without them its credential is not loaded (an operator step of the deploy).
- PRD's merge executor and the auto-merge hand-over need only the shared provider and `AGENT_HUB_CORE_REPOS_ORG`, as on develop; they merge only repositories the provider's chosen installation reaches and the organization lists.
- DEV and STG run every feature; with their own installation they read and write their own synthetic repositories, without one they read nothing.
- A pull request that adds a GitHub path takes its client from `github_access.client_of`, checks the organization it acts for with `Scope.permits`, or binds its writer to it.
