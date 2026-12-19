# ADR-1778: DEV and STG never reach a real DFX repository

Status: Accepted (2026-12-19, owner rule); the hub and the runner carry one fail-closed environment guard from this pull request on.

- [KONZEPT](../KONZEPT.md): [E-90](../KONZEPT.md#e-90), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: Only a `prd` hub and the devices enrolled to it reach the real GitHub.
  A DEV or STG hub never loads a GitHub credential, never reads, writes, fetches, builds or dispatches anything of a real repository and never orders a device to; a device of a DEV or STG hub refuses every request to a real GitHub host before it is sent.
  Non-production works with isolated synthetic fixtures only, and nothing is shared across environments.

(Numbered after its pull request, `adr/README.md`.)

## Owner rule of 2026-12-19

DEV and STG are development environments.
They have zero real access to DFX repositories: no read, no sync, no `git fetch` or clone, no build, no status, no CI, no approval and no write.
The real App "DFX Agent" (`dfx-agent`, App ID 6080269) and every real DFX credential belong to PRD only.
Non-production uses isolated synthetic fixtures only; there is no sharing across environments.

## Context

- [ADR-758](758-three-environments-each-follows-its-branch.md) gives each hub its environment from the host of its public URL; [ADR-906](906-work-management.md) section 11 made that environment the one of the feature switches (`agent_hub.features.environment_of`).
- The hub reached GitHub on several paths of its own.
  The pull reader of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) read, and with it the facts of auto-merge, the inputs of the merge assessment and the coordinator's carry-over, scope, check triage and base-merge overlap.
  The central builds read heads, the glance checked stages, the merge executor of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) wrote merges and the orchestration of [ADR-1661](1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) wrote its live writes.
- Each of them was off only because an operator left a variable unset or a switch off: nothing in the code kept a DEV or STG hub with a credential from using it.
- A device does whatever its hub orders with the GitHub identities it holds: `github.*` operations, bundles over Git's smart HTTP, central builds and `web.request`.

## Decision

### 1. One guard, one environment

`agent_hub.containment.real_github_allowed(environment)` is True only for `prd`.
The environment is `HubConfig.features.environment`, the same value the feature switches use; `local` (development and the test suites) is not `prd`.
Every check compares constants in memory: no statement, no request and no cost on the request path ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).

### 2. The hub outside `prd`

1. **No credential**: `load_config` never reads `AGENT_HUB_GITHUB_APP_ID`, `AGENT_HUB_GITHUB_APP_INSTALLATION_ID` or `AGENT_HUB_GITHUB_APP_KEY`, also not to check them: `HubConfig.github_app` is None and a malformed value stops no start.
2. **The start still runs**: `agent-hub serve` writes one line `agent-hub: github.disabled environment=<env> reason=adr_1778 ignored=<names>`: the environment, that GitHub access is disabled and the names of the variables it ignored, never a value.
3. **Every job returns before any call**, at these places:
   - the App client of the hub's jobs, `agent_hub.pulls.github_app.client_of`: the pull reader (`pulls.reader.reader_of`), the central builds (`centralbuilds.jobs.heads_of`) and the glance (`glance.check.app_of`) take their client from it and get none;
   - through the reader, which then reads nothing: the facts of auto-merge (`automerge.hubfacts.build_due`), the merge assessment's inputs (`mergepolicy.inputs`), the coordinator's reads (`coordinator.carry`, `coordinator.scope`, `coordinator.checks`, `coordinator.basemerge`) and the repository overview, which the reader feeds since ADR-1137 section 9;
   - `agent_hub.pulls.github_app.from_environ`: None outside `prd`, also when no environment is named;
   - the central builds' pass `centralbuilds.jobs.run`: no head read, no build decided, no executor or device told;
   - the central builds' orders in the device state (`central.device_state.provide`): no `central.builds`, `central.build_rules` or `central_builds` for any device;
   - the merge executor: `merging.jobs.execute` returns 0, `merging.jobs.tokens_of` is None whatever the start put in place, so `merging.jobs.wire` wires no writer and the hand-over of auto-merge (`app._merging_started`) stays off;
   - the live writes of the orchestration: `prflow.live.sweep` returns before any read.
4. **Defence in depth**: outside `prd` the hub's GitHub HTTP clients refuse a request to a real GitHub host with the named error `real_github_refused` before it is built.
   The real hosts are `api.github.com`, `github.com`, `codeload.github.com`, `uploads.github.com`, `objects.githubusercontent.com`, `raw.githubusercontent.com` and every name below `github.com` and `githubusercontent.com`.
   The clients:
   - `GitHubApp` (`_contained` in `token` and `_send`): no JWT is signed and no token exchanged;
   - `merging.github_writer.AppWriter` (`_token`): the shared provider is never asked, `available` is False;
   - `prflow.live.GitHubWriter` (`_contained` around its call): the call is never made, `available` is False.
   A client built without an environment counts as outside `prd`.

### 3. The device of a DEV or STG hub

`agent_runner.containment` is the runner's twin.
Every runner command that loads the device's configuration (`agent_runner.cli.CommandContext.config`, the daemon included) takes the environment of the hub the device is enrolled to (its identity's hub, else `AGENT_RUNNER_HUB_URL`) by the same rule.
Outside `prd`, and for a hub outside the three environments, the device refuses before anything is sent:

- every request of `agent_runner.github.client.GitHubClient` to a real GitHub host, through an httpx request hook; the operation fails `rights_denied` with the guard's sentence (`ops.failure`).
  That covers the `github.*` operations, `github.bundle`'s Git fetch (`upload_pack`), tarball downloads and their codeload redirect, the central builds' App reads (`central.buildrun.AppReads`), the approval gate's and the keeper's reads, the device flow and every other caller of the client;
- the external build's `git ls-remote` and `git fetch` (`central.external.Git`), with `source_not_allowed`;
- a `web.request` to a real GitHub host (`vaultuse.web.check`), with `rights_denied` before any secret is placed.

A GitHub double on a host of its own still answers: the synthetic fixtures of DEV and STG keep working.
A process that took no hub acts on no hub's order and is not judged.
That is the CI controller `agent-ci`, which has its own configuration and no hub (section 5).

### 4. Tests

`tests/platform/hub/test_containment.py` and `tests/platform/runner/test_containment.py` use synthetic fixtures only: a recording mock transport that fails the test when a request reaches it where none may, generated keys, invented hosts.
Per guarded path DEV and STG (and `local`) make no call and load no credential even with the credential variables set, and PRD still uses the path; the client refusal; the hub's start on DEV and STG with credentials set; the guard costs no statement.

### 5. What the guard does not cover

- **The CI controller `agent-ci`** ([16-ci-runners.md](../spec/16-ci-runners.md)) holds the App key in its own configuration and talks to its runner over a socket, not to a hub, so it is not enrolled; it is kept out of DEV and STG by the operator step below, and a follow-up lets it take the environment of its runner over the link.
- **GitHub's webhooks into the hub** (`POST /v1/github/webhooks`, [ADR-798](798-github-limit-never-holds-up-work.md)): the hub sends nothing there, it only receives, and it cannot tell a real delivery from one of a double signed with a hook's secret.
  A DEV or STG hub therefore keeps no hook of a real owner: the operator steps retire them and remove every webhook at GitHub that points to a DEV or STG host.
- **A work VM's own network**: a session in a work VM of a DEV or STG device can still open `github.com` by itself; only egress rules of those devices close that, an operator's measure outside this change.
- **Tool downloads** of the CI runner (`agent_runner.ci.build`, released scanner binaries) and the runner's own release feed read no DFX repository and are unchanged.

### 6. Operator steps

1. Remove every real GitHub credential from the DEV and STG hosts: `AGENT_HUB_GITHUB_APP_*` of the hub, any key or installation of "DFX Agent" (6080269), the CI controller's App key and every central record of a real App or token.
   The hub would ignore them; they still must not be there.
2. Key "DFX Agent" (6080269) on PRD only; DEV and STG get no real GitHub App, OAuth App or CI App, only synthetic fixtures.
3. Do not install `agent-ci` with a real App key on a DEV or STG host.
4. Retire every webhook hook of a real owner on the DEV and STG hubs (`agent-platform github webhook list`, then the retire route) and remove at GitHub every webhook of DFXswiss or of an App that points to a DEV or STG host.
5. After the next deploy of DEV and STG, check the hub's start log for the line `agent-hub: github.disabled environment=<env>`.

## Consequences

- PRD is unchanged.
- DEV and STG show the pull reader as `not_configured`, run no central build of a real repository, merge nothing and write nothing on GitHub; their devices refuse every real GitHub request.
- A pull request that adds a path to GitHub takes its client from `client_of` or passes `containment.check` (hub) and uses `GitHubClient` (runner); the shared credential provider of the one App (#1770) is asked only through `merging.jobs.tokens_of` and the writers above, so it passes the guard too.
