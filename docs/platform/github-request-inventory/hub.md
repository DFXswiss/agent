# GitHub request inventory: the hub (src/agent_hub, src/agent_platform, src/agent_core)

This document is part of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md) and of the plan [github-request-inventory.md](../github-request-inventory.md).
It was read from the code at commit `a3896471`.

It lists every request that `src/agent_hub`, `src/agent_platform` and `src/agent_core` send to GitHub, without tests and without `src/agent_doubles`.
The IDs H-01 to H-133 are stable; H-67 to H-70 are not used.

Three findings shape the plan:

- **No request counter for the hub.**
  `hub.github_budget_count` is written only from device reports (`store.record`, called only by the device route of `github_budgets/routes.py`).
  The hub counts none of its own requests anywhere.
  Amended on 2026-12-22: package S0 (#2065) counts every request of the clients of E1 to E5 on each client's own `send` (`agent_hub.github_calls`, `agent_hub_github_requests_total{exit,identity,caller,resource,endpoint,outcome,status}`).
  E6 counts under the client its call is built on, E7 to E9 stay uncounted outside the hub.
  The label `identity`, the credential a request spends, came with ADR-1914, whose capacity view takes its counted requests from this one counter.
  Amended on 2026-12-23: package S1b (#2177) takes the writes among those requests at the same `send` and matches each to its webhook delivery in memory (`agent_hub.github_echo`), sending nothing and counting no request a second time.
- **The live-write job was not wired; it writes behind the switch `hub_pr_live` since #2801.**
  The hub's start registers `prflow.full_writer` on `live.WRITER` while the switches `hub_pr_orchestration` and `hub_pr_live` are on and the one App of DFX Agent is configured.
  H-71, H-73, H-75 to H-77 and H-82 then go over E2; the reads H-72, H-74 and H-78 to H-81 are gone, since no write of this job reads GitHub ([KONZEPT E-93](../KONZEPT.md#e-93)); the job `measuring.publish` still does (section 1, callers of E2), a gap listed in KONZEPT part D.
- **No redelivery job exists.**
  ADR-1937 section 4.7 describes listing and redelivering hook deliveries, but no code in these three trees calls a hooks or deliveries endpoint.

## 1. Exit functions

Every HTTP request to GitHub leaves through one of these functions.

| # | File | Function | What it sends |
|---|---|---|---|
| E1 | `src/agent_hub/pulls/github_app.py` | `GitHubApp._send` | Every request of the reader App client: GraphQL, conditional REST `GET`, token exchange |
| E2 | `src/agent_hub/dfx_app/provider.py` | `DfxAppProvider._exchange` (via `_send`) | Every request of the one DFX Agent App, also all `ScopedClient` REST and GraphQL calls |
| E3 | `src/agent_hub/github_access.py` | `_AppHttp._mint`, `InstalledRepositories.__call__` | Token exchange and `GET /installation/repositories` of the reader App's installation |
| E4 | `src/agent_hub/merging/github_writer.py` | `AppWriter._call` | The merge executor's REST and GraphQL calls with a token from E2 or E3 |
| E5 | `src/agent_hub/release/facts.py` | `Reader._post` | `POST /graphql` for the release facts (`read_one`) and the head of the canary branch (`read_head`) with a token from E2 |
| E6 | `src/agent_hub/prflow/live.py` | `GitHubWriter._call` (an injected `Call`) | The live writes of the pull request orchestration, sent through E2 (note 11) |
| E7 | `src/agent_core/github.py` | `RealGitHub.login_for_code`, `search_open_prs`, `_send_with_deadline` | The legacy hub's OAuth exchange, user lookup, search and issue calls with a person's token |
| E8 | `src/agent_platform/githubapp.py` | `_get` | The command line tool's App JWT reads when a person connects a GitHub App |
| E9 | `src/agent_platform/prwho.py` | `github_author` | One `GET` of a pull request without a credential |

E2 sends `GET /app`, `GET /app/installations/{id}`, the token exchange `POST /app/installations/{id}/access_tokens` and `GET /installation/repositories` itself.
There is no git over HTTPS and no network call of the GitHub CLI in these trees.
`agent_platform/creds.py` `gh_token` runs `gh auth token`, which reads the local login and sends nothing.

### Grep patterns

Run over the three trees with `--include=*.py`:

```text
\b(httpx|aiohttp|urllib|requests|http\.client|urlopen|subprocess|create_subprocess|pycurl|websockets)\b   (import lines)
httpx|aiohttp|urlopen|http\.client|\brequests\.(get|post)|pycurl
api\.github\.com|github\.com|graphql|/app/installations|access_tokens|x-access-token
"git"|'git'|"gh"|'gh'|git clone|git fetch|git push|ls-remote
\.graphql\(|\.rest\(|\.request\(|client_of\(|client_for\(|head_reader_for\(|head_client\(|\.role\(|writer_token\(
installed_repositories\(|refresh_installed\(|InstalledRepositories\(|InstallationTokens\(|AppWriter\(|Reader\(
DfxAppProvider\(|GitHubApp\(|RealGitHub\(
/repos/|/pulls/|/commits/|/check-runs|/statuses|/contents/|/compare/|/git/|/issues/|/actions/|/branches/
/collaborators|/installation|/user\b|/orgs/|/rate_limit|/hooks|/deliveries|/dispatches|/labels|/comments|/reviews|/merge\b
await \w+\.(get|items|file|text|rest)\(|await get\(|yield f"      (the rule modules)
GitHubWriter|live\.WRITER|WRITER\[|OrgWriters                  (all of src)
```

`httpx` appears in 23 files.
The GitHub ones are the nine files of the table above.
The others talk to other services:

- `agent_hub/community/cli.py` and `agent_hub/platform/cli.py`: the hub's own API.
- `agent_hub/loki/*`: the log store.
- `agent_hub/push/sender.py`: web push.
- `agent_platform/{browser,claude,hostchrome,hub,kas,mailsignin,relay,security,telegramlogin,wsclient}.py`: checked for GitHub hosts, none found.

### Callers of each exit

The reader client is made by `github_access.client_for`.
It is a `ScopedReaderApp` over E2 when the settings of the DFX Agent App exist, else a `GitHubApp` over E1.

- **E1 and E2, the reader client:**
  - Job `pulls.read` → `reader.read_pulls` → `Reader._pass` → `reconcile` and `read_pull`.
  - Job `pulls.ready` (every 5 s and at once by an event, #2939) → `ready.run` → `hubfacts.build_told`, with a client of its own under the same rate guard.
    While less than half of one of the installation's two REST budgets or of its GraphQL quota is left (`ready.RESERVE`), it builds only the pulls with a live merge request, or with the clean reviews their base needs, no failed check and no conflict, also while their checks still run (`hubfacts._AWAITED`, #3336).
    It also builds the release pull request then (`_RELEASE`, note 7).
    It sends the rows of a build of the facts, no new exit and no new request row.
    After a Ready that changed nothing else it sends H-14 and the checks of the merge commit, usually 4 requests, in place of a build (note 7, #3487).
  - The same pass → `hubfacts.build_due` → `build` and the rule modules, `mergepolicy.inputs.with_inputs`, `coordinator.basemerge.with_overlap`.
  - The same pass → `coordinator.carry.judge_due` and `coordinator.scope.judge_due`.
  - Job `pulls.ready`, before its builds → `pulls.mergebase.read_due` (#5140).
  - Job `glance.stages` → `check_stages` → `run_pass` → `_check` → `stages.decide` → `AppSource.ask`.
  - Job `centralbuilds.loop` → `run` → `Heads.read` → `_one`.
- **E2, the other paths:**
  - Job `dfx_app.verify` → `verify` and `verify_head_read`.
  - `HubTokens.metered_token` (`token`) → `writer_token` → `_token`, called by E4 and E5.
  - `DfxAppProvider.reach` (whose repositories are `installed_repositories`) ← `Scope.refresh_installed` ← the passes of the reader, `glance.stages`, `centralbuilds.loop` and `merging.execute`.
- **E3:** `Scope.refresh_installed` (the same four jobs) and `InstallationTokens.token` ← `AppWriter._token`, only with a provisioning record `writer=yes`.
- Amended on 2026-12-22: package S1a (#2090) adds one caller to E2 and E3 each, the job `deliveryledger.compare`: `DfxAppProvider.hook_page` (E2) and `AppHookDeliveries.page`, a subclass of `_AppHttp` (E3), list the deliveries of the App's own webhook with its JWT (`GET /app/hook/deliveries`); no new exit.
  The redelivery (`POST /app/hook/deliveries/{id}/attempts`) comes with S1c.
- Amended on 2026-12-23: ADR-1316 D-2 (#2217) adds the job `pulls.linked` as a caller of the reader client (E1 or E2) and of `Scope.refresh_installed` (E2 or E3); no new exit.
  `read_pass` → `read_repo` sends `POST /graphql` with the `state` and `updatedAt` of at most 50 named pull requests of one repository (`linked.query`), at most 5 such queries per 60 s pass and only while the reader client's guard is `ok`.
  A pull request is due again after `RECHECK_OPEN_S` (600 s), a closed one after `RECHECK_CLOSED_S` (6 h), a merged one never; about 300 points per hour at most.
  A `pull_request` delivery writes the same state at once (`linked.from_delivery`), so the read is the reconciliation behind the deliveries.
- Amended on 2026-12-23: #2319 adds one caller to E2, the job `pulls.page_link` (`agent_hub.pulls.page_link.TextWriter`), behind the switch `pull_page_link`.
  With the role `coordinator` and the operation `pull.text` it reads one pull request (`GET /repos/{o}/{r}/pulls/{n}`) right before it writes its text with the page line first.
  The write is `PATCH /repos/{o}/{r}/pulls/{n}` with exactly the field `body` (`provider.TEXT_ONLY`).
  A delivery `pull_request` `opened` or `edited` whose text does not have the line first triggers it: at most one read and one write per judgement and at most `RETRY_MAX` 16 judgements.
  No new exit (the hub call inventory F-PR2319).
- Amended on 2026-12-24: #2441 adds one caller to E2, the job `prflow.dispatch` (`agent_hub.prflow.dispatch.Dispatcher`), only while the switches `hub_pr_orchestration` and `records_decide` are on.
- Amended on 2026-12-26: #2915 adds one caller to E2, the job `prflow.ci_status` (`agent_hub.prflow.cistatus.StatusWriter`), every 15 s while the switches `hub_pr_orchestration`, `records_decide`, `github_mirror` and `github_mirror_checks_model` are on.
  Since #3276 it sends nothing for a head its own task still works on.
- Amended on 2026-12-28: ADR-3794 adds one caller to E2, the job `prflow.run_checks` (`agent_hub.prflow.runchecks` with `checkrun.CheckWriter`, role `coordinator`, operation `run.display`), every 15 s while the switch `github_mirror_checks_model` is on.
  It sends H-118 twice per dispatched run, once more for a check run no row names, and reads nothing at GitHub; the job `prflow.ci_status` sends H-104 through the same operation.
  No new exit.
- Amended on 2026-12-24: #2549 adds one caller to E2, the job `records.outside_light` (`agent_hub.records.outside_light.Dispatches`, role `coordinator`, operation `actions.dispatch`), only while the switch `pull_records_outside_hub` acts; it sends H-77 for a pull request outside the core list.
  With the role `coordinator` and the existing operation `actions.dispatch` it sends H-77, `POST /repos/{o}/{r}/actions/workflows/{file}/dispatches`, once per light workflow of a marked intent `ci_dispatch` or `ci_recover`, and nothing else (`Dispatcher._call`); it reads nothing at GitHub.
  Each marked intent is sent at most once (`prflow.live` leaves it out), at most `LIMIT` 100 per page and `PAGES` 10 pages per pass every 30 s; no new exit.
- Amended on 2026-12-26: #2810 adds one caller to E2, the job `workflowruns.send` (`agent_hub.workflowruns.sender.Sender`, role `coordinator`, operations `actions.dispatch` and `actions.runs`).
  It sends H-111 or H-112 once per request a user's agent stored (contracts/changes/WORKFLOW-RUNS.md), at most `LIMIT` 20 per pass every 5 s, and reads nothing at GitHub; no new exit.
- Amended on 2026-12-28: with #3800 the job `workflowruns.send` also re-runs a run in a repository the hub does not coordinate, by H-112 and with no further request; it reads nothing there.
- Amended on 2026-12-24: #2490 adds one caller to the reader client (E1 and E2), the job `release.overview` (`agent_hub.release.overview.run_pass` → `read_one`), only while the switch `merge_requests` is on.
  For an open release pull request of DFXswiss/agent it asks GraphQL once per pair of its head and the head of `main`: one query per 100 commits `main` does not have (`PAGES` 40 at most) and one for the names of the migrations and the feature switches at both commits.
  The client's rate guard is asked before each read, every answer carries `rateLimit`, and a failed read is asked again after `RETRY` 60 seconds at the earliest.
  While such a pull request is open, every pass (30 seconds) also reads over REST which checks GitHub requires on `main` (`agent_hub.release.rules.run_pass`): `GET /repos/{o}/{r}/rules/branches/main` (one page as a rule, `RULE_PAGES` 10 at most) and `GET /repos/{o}/{r}/branches/main`, both conditional on their ETag, so an unchanged answer costs no quota.
  It writes nothing at GitHub; no new exit.
- Amended on 2026-12-26: #2889 adds one caller to E2, the job `release.records` (`agent_hub.release.record_status.StatusWriter`), with the role `coordinator` and the new operation `status.release`.
  It sends `POST /repos/{o}/{r}/statuses/{sha}` with the result of a finished review of a release, on the head of an open release pull request, and reads nothing at GitHub.
  Each result is sent once; one GitHub did not take is sent again after 30 seconds and then after growing waits of at most 15 minutes, while the pull request stays open at that head.
  No new exit.
- Amended on 2026-12-27: #3152 adds one caller to E2, the job `measuring.publish` (`agent_hub.measuring.writer.ResultWriter`), with the role `coordinator` and the new operation `measuring.results`.
  Once per finished measuring run it reads the heads of develop and of the branch `measuring/results`, the open pull request of that branch, the changed lists (`contents` of the directory each one is in, which also names the folder of its entries, and `git/blobs`) and the commit of the branch.
  It then sends `POST …/git/trees`, `POST …/git/commits`, `POST …/git/refs` or `PATCH …/git/refs/heads/measuring/results`, and `POST …/pulls` or `PATCH …/pulls/{n}`: at most 12 requests per run.
  A pass that fails is repeated every 30 seconds for at most six hours; the provider's rate guard holds it like every other caller.
  Since #4536 a refresh of the open pull request (#4486) reads no commit, because the run keeps the heads that are the hub's own: at most 11 requests.
  Since #4596 a refresh that broke off is finished with two writes and no read (`PATCH …/git/refs/heads/measuring/results`, `PATCH …/pulls/{n}`), from the commit and the text the run keeps and the head the central synchronizer read.
  No new exit.
- Amended on 2026-12-27: #3205 adds one caller to E2, the job `measuring.source` (`agent_hub.measuring.sources.SourceReader`), with the role `reader` and the new operation `measuring.source`.
  For a VM of a measuring run that waits for its source it sends `GET /repos/{o}/{r}/tarball/{sha}`, once per repository the VM needs, and keeps the link of the redirect, which it never follows; no code reaches the hub.
  VMs that wait at the same time share a link, a failed read is repeated every 5 seconds for at most 20 minutes, and nothing is read while no VM waits.
  No new exit.
- Amended on 2026-12-27: #3234 adds one caller to `SourceReader` (E2, role `reader`, operation `measuring.source`), the job `pulls.skips` (`agent_hub.pulls.skips.Source`), which counts the tests a core repository skips in its code.
- Amended on 2026-12-30: #4534 (ADR-1316 P11a and P11b) adds the jobs of the hub's CI controller as callers of E2, only for the repositories whose checks the platform runs itself (`light.PLATFORM`) and only while no device's CI controller does (`agent_hub.cicontrol.lead`):
  - `cicontrol.plan` (5 s) reads `.agent/ci.json` of a base it has not read (H-120, role `reader`, operation `measuring.source`);
  - `cicontrol.links` (3 s) asks for the download link of a head a device takes (H-114, `sources.SourceReader.link`);
  - `cicontrol.statuses` (5 s) and `cicontrol.migrations` (15 s) write commit statuses (H-121 and H-122, role `coordinator`, operation `status.hub`);
  - `cicontrol.releases` (30 s) opens a release pull request (H-123, role `coordinator`, operation `pull.release`).
- Amended on 2026-12-30: ADR-4550 lets `cicontrol.statuses` write check runs (H-125, role `coordinator`, operation `ci.checks`); H-121 is left for a name of which a commit status stands on the head already.
  Both take their room, as H-122 does, from the shared budget of note 11.
  The device's controller sent the same writes with a key of its own and polled every open pull request; the hub reads those from its records.
  For a private repository it sends `GET /repos/{o}/{r}/tarball/{sha}` once per read; a public one needs no request of the API.
  A repository is read only when its head changed, at most once in three hours, or one hour after a failed read: at most eight counted requests a day and private repository, and 24 only when every read fails.
  It then downloads the archive itself from GitHub's archive host (`codeload.github.com`), which is no request of the API and spends no quota; the code passes through memory and is stored nowhere (E-67).
  Each pass, every 30 seconds, first calls `Scope.refresh_installed` (E2 or E3) like the jobs above; all share one scope, and the first caller asks GitHub again once 300 seconds have passed since the start of the request that gave the last answer, or 30 seconds since the start of one that failed or gave a partial answer.
  No new exit.
- Amended on 2026-12-31: #4629 wakes `cicontrol.statuses` and `cicontrol.plan` by the event, so a check that ended before its start was written costs two writes instead of one, and lets a facts build read the lists of a name in two more cases (note 8).
- Amended on 2026-12-31: a facts build of a head with a skipped run no list names asks for the tip of the base and its workflow listing, and where the workflow is gone for the comparison and the trusted configuration at that commit (H-126, ADR-695); no new caller and no new exit.
  Before it leaves the run out it asks for the jobs of the run, once per run and attempt while the answer proves them.
  A build that left such a run out asks for the tip once more at its end; H-124 answers that read of the tip where the build makes it already.
  It also asks for the workflow runs (H-24) of a head with a skipped check run where the lifecycle names no workflow, which such a build did not ask before.
  `warm` asks none of these reads ahead for the next head built there: what is asked only for a skipped check run is not learned (`hubfacts._only_here`), so a head without one asks neither for the workflow runs nor for a tip.
- Amended on 2027-01-01: #5140 lets the job `pulls.ready` read the merge base of each head whose light checks the hub runs (H-129, `pulls.mergebase.read_due`, its own client), also below its reserve.
  A new start of a check has it read once more.
  `cicontrol.links` takes it from the database and asks for the download link of that commit as well (H-114); no new exit.
  While GitHub names no merge base, the head is asked again after `RETRY_SECONDS` (30 s), as long as a check of it waits.
- Amended on 2027-01-02: #5492 lets the read of a pull request outside the core list (H-97, `outside_read._beside`) ask three things more for a head without any check (H-130 to H-132) and the state of an earlier pull request no row of the hub names (H-133), over the same client and its rate guard; no new exit.
- Amended on 2026-12-23 (#2187): package S1c adds to the same job `deliveryledger.compare`, with no new exit:
  - E2, the App's JWT: `DfxAppProvider.hook_redeliver` (`POST /app/hook/deliveries/{id}/attempts`) and `DfxAppProvider.hook_address` (`GET /app/hook/config`, at most once an hour per hook), sent like `hook_page` as requests of the ledger.
  - E3, the reader App's JWT: `AppHookDeliveries.redeliver` and `AppHookDeliveries.address`, the same two endpoints.
- Amended on 2026-12-31 (#4715): the same job reads the content of a delivery whose five redeliveries did not bring it, `GET /app/hook/deliveries/{id}`, with no new exit.
  E2 sends it with `DfxAppProvider.hook_content` and E3 with `AppHookDeliveries.content`, within the bounds of the redeliveries.
- **E4:** job `merging.execute` → `executor.run_pass` → `_run` → `_look`, `_retried`, `_record`, `_out_of_queue` → `merged_at`, `queued`, `dequeue`, `merge`.
  Amended on 2026-12-31 (#4680): the same job → `_run` → `_based` → `_take_base` sends H-128 over E2 (role `coordinator`, operation `pull.base`); the reads H-127 it decides on are the facts build's.
- **E5:** job `release.facts` → `collect` → `read_facts` → `read_one`, and → `canary.read_heads` → `read_head`.
  `read_head` is one GraphQL read of `ref(refs/heads/release-canary){oid signature parents}` per organization with a waiting canary task and pass of 30 s, at most 20 per pass (ADR-1821 section 13); while no canary waits it reads nothing.
- **E6:** job `prflow.live` → `sweep` → `run_pass` → `_carried_out` → `OrgWriters.write`.
  Since WP-29b (#1939) also job `prflow.ready` (`INTERVAL_SECONDS` 10 s) → `sweep` → `run_pass` → `_held_write` → `OrgWriters.writer_of(org)` → `GitHubWriter._lifecycle` for the intents of the mode `hub` (`ready` and its `draft_hold` compensation), with the node ID the central reader keeps (`hub.core_pull.node_id`), so no H-72 read.
  Amended on 2026-12-24 (#2531): behind the switch `pull_records_outside_hub` the hub's start registers the Ready-only writer `prflow.ready_writer` for the organization of its installation (role `coordinator`, operation `pull.lifecycle`, over E2), so `prflow.ready` reaches H-73.
  Behind the same switch the job `records.outside_write` (`INTERVAL_SECONDS` 10 s) → `run_pass` → `_carried_out` → `OrgWriters.write` sends H-73 for a Ready outside the core list, with the node ID of H-97.
  Amended on 2026-12-26 (#2801): while the switch `hub_pr_live` is on the start registers the full writer `prflow.full_writer` instead (role `coordinator` over E2), so `prflow.live` reaches H-71, H-75 to H-77 and H-82, and the two jobs above reach H-73 through it.
  Amended on 2026-12-28: `prflow.live` no longer sends H-73, since the planner's `draft_hold` is a record alone ([ADR-1661](../adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)).
- Amended on 2026-12-24: #2558 adds one caller to E1 and E2, the same pass → `records.outside_merge.build_due` → `hubfacts.build` and `mergepolicy.inputs.with_inputs`, only while the switches `pull_records_outside_hub` and `merge_executor` are on (note 16).
  It sends the rows H-14 to H-56 of a pull request outside the core list over the client of H-97, so the reader's one rate guard holds it; no new exit and no new request row.
  The job `records.outside_merge` sends nothing; it asks E4, whose `merging.execute` then sends H-62 to H-66 for such a pull request as for any other, with the writer of the shared provider (role `writer`, operation `merge`).
- **E7:** routes of `agent_core/app.py`: `/auth/github/callback`, `/api/prs`, `/api/assignments` (GET and POST) and `/api/assignments/{owner}/{name}/{number}/comments`.
- **E8:** command `agent-platform github connect --org --app-id` → `creds.github_connect` → `connect_app` → `describe`.
- **E9:** command `agent-platform pr who` → `pr_who`.

### Modules that mention GitHub but send nothing

- **Webhook side:** `webhooks/*` (receive, store, relay to devices and to the reader's queue), `pulls/handoff.py`, `pulls/queue.py`.
- **Rules over stored rows, pulls:** `pulls/{store,derive,rules,a38_reviews,read,routes,overview,history,sync,tasks,ignores,device_pull}.py`.
- **Rules over stored rows, auto-merge:** `automerge/{store,conditions,reads,orders,routes,models}.py` and `automerge/rules/{checks,light,paths,reviews,methods,guard_copy,pull_text,text}.py`.
- **Rules over stored rows, merge assessment:** `mergepolicy/{engine,assess,constraints,contract,profile,shadow,routes}.py`.
- **Rules over stored rows, coordinator:** `coordinator/{machine,store,jobs,light,texts,turns}.py`.
- **Rules over stored rows, orchestration:** `prflow/{plan,facts,store,jobs,triggers,handoff,writepath,view,routes}.py`.
- **Rules over stored rows, release and stages:** `release/{approvals,gate,stale,trust,text,targets,routes}.py` and `glance/{stages,read,routes}.py`.
- **Stored identity and budget data:** `github/{routes,identities,device_state}.py`, `dfx_app/{binding,identity,boundary,socket_key,shared}.py`, `github_budgets/*`, `credentials/*`, `central*`, `autofix/*`.
- **Operations:** `operations/*` are carried out by devices, not by the hub.
- **Command line tool:** `agent_platform/{pulls,identities,automerge,repos,waiting,prmerge,prrules,pullstate,displays}.py` call only the hub's API.

## 2. Inventory table

One row per distinct call site: one endpoint in one function.
"Reader" in the column Class means the hub's reader identity of note 1.

| ID | File | Function | API | Endpoint or query | Trigger | Frequency rule | Class | Answer used for | Freshness needed |
|---|---|---|---|---|---|---|---|---|---|
| H-01 | src/agent_hub/pulls/github_app.py | `_exchange` | REST | `POST /app/installations/{id}/access_tokens` | First call of a reader client and its renewal | Once per `TOKEN_RENEW_SECONDS` 3000 s per client (note 2) | App JWT of the reader App; refused while the guard holds | Installation token in memory | 50 min, GitHub's expiry |
| H-02 | src/agent_hub/github_access.py | `_mint` | REST | `POST /app/installations/{id}/access_tokens` | `InstalledRepositories.__call__` and `InstallationTokens.token` | Once per scope read (300 s); per repository and permission set once per `KEPT_SECONDS` 300 s, plus note 10 | App JWT of the reader App; no guard | Token for H-03 or for the merge writer | Minutes |
| H-02a | src/agent_hub/github_access.py | none | - | removed by the follow-up of #4357; was `verify_due` with `GET /app/installations/{id}` | - | - | - | A kept token of `InstallationTokens` ends `KEPT_SECONDS` 300 s after its exchange (H-02, ADR-1759 s. 3) | - |
| H-03 | src/agent_hub/github_access.py | `__call__` | REST | `GET /installation/repositories?per_page=100&page=` | Timer: `Scope.refresh_installed`; an installation event | Once per `INSTALLED_SECONDS` 300 s × pages ≤ 10 and per such event | Reader App installation token, core bucket; no guard | In-memory scope of repositories the hub may use | 5 min; a removed repository must stop being read |
| H-04 | src/agent_hub/dfx_app/provider.py | `verify` | REST | `GET /app` | Timer `dfx_app.verify`, `_fresh` before a token, `renew` on an installation event | Once per 300 s job pass and per such event | App JWT of DFX Agent App; provider guard | Identity binding (App ID and slug) | ≤ `VERIFY_SECONDS` 600 s |
| H-05 | src/agent_hub/dfx_app/provider.py | `verify` | REST | `GET /app/installations/{id}` | Same as H-04 | Once per 300 s job pass | App JWT of DFX Agent App; provider guard | Installation, account, permissions, suspension | ≤ 600 s |
| H-06 | src/agent_hub/dfx_app/provider.py | `_named` (`_head_checked`) | REST | `GET /app/installations/{id}` (head read installation) | Timer `dfx_app.verify`, switch `head_read_installation` | Once per 300 s while the switch is on (note 3) | App JWT of DFX Agent App | Verified head read installation | ≤ 600 s |
| H-06a | src/agent_hub/dfx_app/provider.py | `_named` (`verify_further`) | REST | `GET /app/installations/{id}` (further installation, ADR-2842), then its H-08 and H-09 | Timer `dfx_app.verify`; `installed_repositories` (note 4) | Once per 300 s and further installation | App JWT of DFX Agent App; the installation's own guard | Verified installation and its repositories | ≤ 600 s |
| H-07 | src/agent_hub/dfx_app/provider.py | `_token` | REST | `POST /app/installations/{id}/access_tokens` with one repository | First use, renewal; each use of `merge.workflows` | Once per (role, operation, repository) per 55 min, once more per `401`; per use of `merge.workflows` (note 10) | App JWT of DFX Agent App; provider guard | Least-privilege token in memory | Until 300 s before expiry |
| H-08 | src/agent_hub/dfx_app/provider.py | `_installed` | REST | `POST /app/installations/{id}/access_tokens` (metadata) | `installed_repositories` from each scope, and H-06 | Once per 300 s per scope object (note 4) | App JWT of DFX Agent App; provider guard | Token for H-09, used once | Minutes |
| H-09 | src/agent_hub/dfx_app/provider.py | `_installed` | REST | `GET /installation/repositories?per_page=100&page=` | Same as H-08 | Once per 300 s per scope × pages ≤ 10 | DFX Agent App installation token (metadata), core bucket | Scope of the reader and of the merge writer | 5 min |
| H-10 | src/agent_hub/pulls/reader.py | `reconcile` | GraphQL | `Reconcile`: a page of 100 open pulls, repository facts, branches (note 5) | Timer `pulls.read` 1 s; a queued `repo` or `branch` key | `RECONCILE_SECONDS` 60 (300 slow) × repositories × pages | Reader guard, GraphQL points (note 1) | Diff against `hub.core_pull`, `hub.core_repo`, `hub.core_branch` | 60 s net for missed deliveries |
| H-11 | src/agent_hub/pulls/reader.py | `read_pull` | GraphQL | `Pull`: list fields, merged state, comment bodies, head contexts (note 6) | Queue key `pull` from deliveries, reconcile, `mergeable` retry | Once per queued pull × pages of 100; ≥ 3 s apart | Reader guard, GraphQL points (note 1) | `store.write_pull`: `hub.core_pull`, `hub.core_check`, review rows | Seconds; feeds merge readiness |
| H-12 | src/agent_hub/glance/github.py | `ask` | GraphQL | Per branch `ref{target{oid} compare{status behindBy}}`, per pull `mergeCommit{oid}` | Timer `glance.stages` `PASS_SECONDS` 150 | ≤ `TAKE` 5 pulls per pass × ≤ 5 queries; only while the guard is `ok` | Hub reader guard, GraphQL points; reader (note 1) | `hub.core_pull_stage` | Minutes; display of stages |
| H-13 | src/agent_hub/centralbuilds/jobs.py | `_one` | REST | `GET /repos/{o}/{r}/branches/{branch}` | Timer `centralbuilds.loop` `INTERVAL_SECONDS` 60 | Once per rule in force per 60 s, conditional | Hub reader guard, core bucket, 304 free; reader (note 1) | Head SHA for the build decision | 60 s |
| H-14 | src/agent_hub/automerge/hubfacts.py | `build` | REST | `GET /repos/{o}/{r}/pulls/{n}` | Facts build of a due pull, or its Ready alone (note 7) | Twice per build (start, head-moved check), once per Ready alone, up to 3 more while `mergeable` is null | Reader, core bucket, 304 free (note 1) | Facts `open`, `draft`, `fork`, `mergeable`, base and head | Seconds before a merge decision |
| H-15 | src/agent_hub/automerge/hubfacts.py | `build` | REST | `GET /repos/{o}/{r}` | Facts build, only when the pull names no default branch | At most once per build | Reader, core bucket, 304 free (note 1) | Default branch | Hours |
| H-16 | src/agent_hub/automerge/hubfacts.py | `changed_files` | REST | `GET /repos/{o}/{r}/pulls/{n}/files?per_page=100&page=` | Facts build | Once per build × pages ≤ `FILE_PAGES` 30 | Reader, core bucket, always counted (note 1), once per base and head SHA (note 7) | Facts `protected`, `change_class`, `fork_approval` | Per head |
| H-17 | src/agent_hub/automerge/rules/guard_config.py | `trusted` | REST | `GET /repos/{o}/{r}/contents/.github/pr-guard.json?ref={default}` | Facts build, `light_passes`, `with_inputs` | Up to 3 per build, same address | Reader, core bucket, 304 free (note 1) | Trusted guard configuration | Minutes; changes by a merge to the default branch |
| H-18 | src/agent_hub/automerge/hubfacts.py | `classes_of` | REST | `GET /repos/{o}/{r}/contents/.github/auto-merge.json?ref={default}` | Facts build | Once per build | Reader, core bucket, 304 free (note 1) | Path classes for `change_class` | Minutes |
| H-19 | src/agent_hub/automerge/rules/migrations.py | `read_series` | REST | `GET …/contents/.agent/migrations.json` and `…/migration-ids.json` at the base | Facts build via `state` and `files` | 2 files × 2 calls per build | Reader, core bucket, 304 free (note 1) | Facts `migrations`, `migration_files` | Minutes |
| H-20 | src/agent_hub/automerge/rules/policy.py | `approval_state` | REST | `GET …/commits/{head}/check-runs?check_name=&filter=all` | Facts build where the policy removed the guard | Once per build × pages ≤ 10 | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | Fact `guard` from the approval check run | Seconds before a merge |
| H-21 | src/agent_hub/automerge/rules/policy.py | `trusted_states` | REST | `GET …/commits/{sha}/statuses?per_page=100&page=` | Facts build where the guard status applies | Once per build × pages ≤ `STATUS_PAGES` 100 | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | Fact `guard` from the guard's status and its creator | Seconds before a merge |
| H-22 | src/agent_hub/automerge/hubfacts.py | `check_lists`, `_own_runs` | REST | `GET …/commits/{sha}/check-runs?per_page=100&page=` | Facts build; `mergepolicy.inputs.release_gate` | Head and merge commit × pages ≤ 10 (note 8) | Reader, core bucket, 304 free (note 1); mirror (7) | Facts `checks`, `red_checks`; merge commit rows in `hub.core_check` | Seconds before a merge |
| H-23 | src/agent_hub/automerge/hubfacts.py | `check_lists` | REST | `GET …/commits/{sha}/status?per_page=100` | Same as H-22 | Head and merge commit per build (note 8) | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | Commit statuses for the same facts | Seconds before a merge |
| H-24 | src/agent_hub/automerge/hubfacts.py | `workflow_runs` | REST | `GET …/actions/runs?head_sha=&per_page=100&page=` | Facts build: lifecycle names workflows, or a check run is skipped | Head and merge commit per build × pages ≤ 10 | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | `light_missing`, required workflows, ignored suites | Seconds to a minute |
| H-25 | src/agent_hub/coordinator/checks.py | `annotations_of` | REST | `GET …/check-runs/{id}/annotations?per_page=50` | Facts build with ended runs | ≤ `READS` 10 per build, as many for the other red runs of a coordinator pull, + 1 to 21 (note 7) | Reader, core bucket, 304 free (note 1) | Facts `check_details`: runs a time limit stopped, and `triage`: kind of each red check | Per head |
| H-26 | src/agent_hub/coordinator/checks.py | `_workflow_runs` | REST | `GET …/actions/runs?head_sha=` | Facts build of a coordinator pull, in `rerun` | Once per build × pages ≤ 10 | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | Triage: whether a failed run may be re-run | Minute |
| H-27 | src/agent_hub/automerge/rules/gate.py | `light_passes` | REST | `GET /repos/{o}/{r}/pulls/{n}` | Facts build | Once per build, same address as H-14 | Reader, core bucket, 304 free (note 1) | Base and labels for the light-check rule | Seconds |
| H-28 | src/agent_hub/automerge/rules/gate.py | `branches` | REST | `GET /repos/{o}/{r}` | Facts build, only without a default branch in the pull | At most once per build | Reader, core bucket, 304 free (note 1) | Default branch | Hours |
| H-29 | src/agent_hub/automerge/rules/gate.py | `light_passes` | REST | `GET …/actions/runs?head_sha=` | Facts build when the light rule is known | Once per build × pages ≤ 10 | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | Fact `checks` held by the light rule | Seconds before a merge |
| H-30 | src/agent_hub/automerge/rules/gate.py | `head_runs` | REST | `GET …/commits/{sha}/check-runs?filter=all` | Facts build when the light rule names checks | Once per build × pages ≤ 10 | Reader, core bucket, 304 free (note 1); a draft head from the mirror (7) | Light checks by name | Seconds before a merge |
| H-31 | src/agent_hub/automerge/rules/gate.py | `gate_passes` | REST | `GET` pull, check-runs, status, statuses, gate file | Never: the hub calls without `gated` (note 9) | Zero at this commit | Would be reader, core bucket | Nothing | None |
| H-32 | src/agent_hub/automerge/rules/guard.py | `guarded` | REST | `GET …/issues/{n}/comments?per_page=100&page=` | Facts build | Once per build × pages ≤ `COMMENT_PAGES` 20 | Reader, core bucket, 304 free (note 1) | Facts `review1`, `review2` and review bodies | Seconds after a review comment |
| H-33 | src/agent_hub/automerge/rules/guard.py | `_files` | REST | `GET …/pulls/{n}/files` | Facts build | Once per build, same address as H-16 | Reader, core bucket, always counted (note 1), once per base and head SHA (note 7) | Markdown-only and carry rules of the reviews | Per head |
| H-34 | src/agent_hub/automerge/rules/guard.py | `_timeline` | REST | `GET …/issues/{n}/timeline?per_page=100&page=` | Facts build | Once per build × pages ≤ 20 | Reader, core bucket, 304 free (note 1) | Fact `draft_hold` | Seconds to a minute |
| H-35 | src/agent_hub/automerge/rules/guard_reviews.py | `head_committed_at` | REST | `GET …/commits/{sha}` | Facts build, review counting | Once per head and per declared older head | Reader, core bucket, 304 free (note 1) | Whether a review comment is newer than its head | Per head, immutable |
| H-36 | src/agent_hub/automerge/rules/guard_reviews.py | `review_rules_bound` | REST | `GET …/contents/REVIEW.md?ref={base_sha}` | Facts build | Once per build, twice where the tip lacks it (note 7) | Reader, core bucket, 304 free (note 1) | Whether review rules bind the base | Per base SHA, immutable |
| H-37 | src/agent_hub/automerge/rules/guard_reviews.py | `review_rules_bound` | REST | `GET …/commits/{base_sha}` | Facts build, when REVIEW.md is missing | At most twice per build (note 7) | Reader, core bucket, 304 free (note 1) | Tells a missing file from a missing commit | Immutable |
| H-38 | src/agent_hub/automerge/rules/guard_reviews.py | `history_relation` | REST | `GET …/compare/{earlier}...{later}` | Facts build, for a review of an older head | 2 per covering review head | Reader, core bucket, 304 free (note 1) | Whether an older review still covers the head | Per pair, immutable |
| H-39 | src/agent_hub/automerge/rules/visual_copy.py | `_tree` | REST | `GET …/git/trees/{sha}` | Facts build, visual baseline carry via `drive` | Per path step of the baseline directory | Reader, core bucket, 304 free (note 1) | Carry of a review over a baseline-only commit | Immutable |
| H-40 | src/agent_hub/automerge/rules/visual_copy.py | `_poster` | REST | `GET …/collaborators/{login}/permission` | Same carry | Once per approving comment | Reader, core bucket, 304 free (note 1) | Whether the approver may write | Minutes |
| H-41 | src/agent_hub/automerge/rules/visual_copy.py | `cover` | REST | `GET …/commits/{head}` | Same carry | Once per carry | Reader, core bucket, 304 free (note 1) | Parents and files of the carrying commit | Immutable |
| H-42 | src/agent_hub/automerge/rules/visual_copy.py | `cover` | REST | `GET …/git/blobs/{sha}` | Same carry | Once per blob SHA, ≤ `MAX_BASELINES` 100, no ETag | Reader, core bucket, always counted (note 1) | PNG verdict per blob, kept without content | Immutable |
| H-43 | src/agent_hub/automerge/hubfacts.py | `_approvals` | REST | `GET …/pulls/{n}/reviews?per_page=100&page=` | Facts build | Once per build × pages ≤ 10 | Reader, core bucket, 304 free (note 1) | Facts `changes_requested`, `approvals` | Seconds after a review |
| H-44 | src/agent_hub/automerge/hubfacts.py | `_approvals` | REST | `GET …/collaborators/{login}/permission` | Facts build | Once per approver, ≤ `MAX_APPROVALS` 100 | Reader, core bucket, 304 free (note 1) | Counts only approvers who may write | Minutes |
| H-45 | src/agent_hub/automerge/rules/text_read.py | `contributing` | REST | `GET …/contents/.github?ref={base}`, then `GET …/contents/{CONTRIBUTING path}?ref={base}` (note 19) | Facts build | Listing, then each asked path, once per `build_due` call (#2076) | Reader, core bucket, 304 free (note 1) | Fact `wording`: the repository's text rule | Minutes |
| H-46 | src/agent_hub/automerge/rules/text_read.py | `files` | REST | `GET …/pulls/{n}/files` | Facts build, when the rule needs files | Once per build, same address as H-16 | Reader, core bucket, always counted (note 1), once per base and head SHA (note 7) | Markdown-only exemption of the text rule | Per head |
| H-47 | src/agent_hub/automerge/hubfacts.py | `head_time` | REST | `GET /repos/{o}/{r}/activity?ref=refs/heads/{branch}` | Facts build | Once per build | Reader, core bucket, 304 free (note 1) | Fact `head_at` (push time) | Per head |
| H-48 | src/agent_hub/automerge/hubfacts.py | `head_time` | REST | `GET …/commits/{head}` | Facts build, when a push time was found | Once per build | Reader, core bucket, 304 free (note 1) | Fact `head_at` (committer time) | Immutable |
| H-49 | src/agent_hub/automerge/declared.py | `_text` | REST | `GET …/contents/{feature files}?ref={head or merge base}` | Facts build of a declared `feature_off` class | Up to 4 files per build | Reader, core bucket, 304 free (note 1) | Fact `class_check` | Per head |
| H-50 | src/agent_hub/automerge/declared.py | `_file` | REST | `GET …/contents/{features file}?ref=` | Same as H-49 | Head and merge base per build | Reader, core bucket, 304 free (note 1) | Switch values for `class_check` | Per head |
| H-51 | src/agent_hub/automerge/declared.py | `merge_base` | REST | `GET …/compare/{base_sha}...{head}` | Same as H-49 | Once per build | Reader, core bucket, 304 free (note 1) | Merge base for the switch comparison | Immutable per pair |
| H-52 | src/agent_hub/automerge/hubfacts.py | `merge_methods` | REST | `GET /repos/{o}/{r}` | Facts build | Once per build | Reader, core bucket, 304 free (note 1) | Fact `merge_methods` | Hours |
| H-53 | src/agent_hub/automerge/hubfacts.py | `merge_methods` | REST | `GET …/rules/branches/{base}?per_page=100` | Facts build | Once per build | Reader, core bucket, 304 free (note 1) | Fact `merge_methods` from rulesets | Hours |
| H-54 | src/agent_hub/coordinator/basemerge.py | `overlap` | REST | `GET …/compare/{base}...{head}` and `{head}...{base}` | Facts build of a conflicting coordinator pull | Up to 2 per build while the switch `coordinator_base_merge` is on, the second only after the first answered | Reader, core bucket, 304 free (note 1) | Files both sides changed, for the conflict job | Minute |
| H-55 | src/agent_hub/mergepolicy/inputs.py | `release_gate` | REST | `GET …/rules/branches/{base}?per_page=100&page=` | Facts build while `merge_executor` is on | Once per build × pages ≤ `RULE_PAGES` 10 | Reader, core bucket, 304 free (note 1) | `merge_policy`: required contexts of the base | Minutes |
| H-56 | src/agent_hub/mergepolicy/inputs.py | `with_inputs` | REST | `GET /repos/{o}/{r}` | Facts build while `merge_executor` is on | Once per build | Reader, core bucket, 304 free (note 1) | Default branch for the trusted profile | Hours |
| H-57 | src/agent_hub/coordinator/carry.py | `tree` | REST | `GET …/git/commits/{sha}` | In the `pulls.read` pass, `carry.judge_due` | Per head of a judged run; ≤ `PER_PASS` 5 tasks per 30 s | Reader, core bucket, 304 free (note 1) | Carry-over of a review to the same tree | Immutable |
| H-58 | src/agent_hub/coordinator/carry.py | `diff` | REST | `GET …/compare/{base}...{sha}` without ETag | Same as H-57 | Per head of a judged run | Reader, core bucket, always counted (note 1) | Merge base and patch-id for the carry | Per head |
| H-59 | src/agent_hub/coordinator/carry.py | `review2_counts` | REST | `GET …/issues/comments/{id}` | Same as H-57 | Once per carried Review 2 candidate | Reader, core bucket, 304 free (note 1) | Whether the older Review 2 comment counts | Per comment |
| H-60 | src/agent_hub/coordinator/scope.py | `judge` | REST | `GET …/compare/` × 3 (interdiff, own, reviewed) without ETag | In the `pulls.read` pass, `scope.judge_due` | 3 per task; ≤ 5 tasks per 30 s | Reader, core bucket, always counted (note 1) | Scope of a later Review 1 in the driver state | Per head |
| H-61 | src/agent_hub/release/facts.py | `read_one` | GraphQL | `pullRequest{state … potentialMergeCommit{…} latestOpinionatedReviews}`, `ref(main){oid}` | Timer `release.facts` `INTERVAL_SECONDS` 30 | Once per open release pull per 30 s, ≤ `PULLS_PER_PASS` 20 | DFX Agent App token `merge.read`; no guard | `hub.release_fact` | ≤ `MAX_AGE` 180 s, release approval and its GitHub approval |
| H-62 | src/agent_hub/merging/github_writer.py | `merged_at` | REST | `GET /repos/{o}/{r}/pulls/{n}` | `merging.execute` 10 s: look, retry, after dequeue | Once per look of an enqueued request per `RECHECK_SECONDS` 60 | Writer identity, read scope; no guard (note 10) | Whether the pinned head is merged, and its commit | Seconds; prevents a second merge |
| H-63 | src/agent_hub/merging/github_writer.py | `_pull` | GraphQL | `pullRequest{id mergeQueueEntry{id}}` | `queued`, `dequeue`, `_enqueue`, `_settled` | Once per look per 60 s; 1 to 2 around each queue mutation | Writer identity, read or write scope; no guard (note 10) | Merge queue membership | Seconds |
| H-64 | src/agent_hub/merging/github_writer.py | `_put` | REST | `PUT /repos/{o}/{r}/pulls/{n}/merge` | `merging.execute`, a claimed merge request | Once per attempt, ≤ `MAX_ATTEMPTS` 3; once more after a refusal naming `workflows` (note 10) | WRITE or WORKFLOWS by the head's facts; writer identity (note 10) | The merge; state of `hub.merge_request` | Not replaceable |
| H-65 | src/agent_hub/merging/github_writer.py | `_send` | GraphQL | Mutation `enqueuePullRequest` | After a 405 that names the merge queue | Once per merge request; once more after an error naming `workflows` | The scope of H-64; writer identity (note 10) | Enqueue into the merge queue | Not replaceable |
| H-66 | src/agent_hub/merging/github_writer.py | `dequeue` | GraphQL | Mutation `dequeuePullRequest` | A stopped enqueued request (cancel, freeze, moved head) | Once per stopped request | WRITE; writer identity (note 10) | Take the pull out of the merge queue | Not replaceable |
| H-71 | src/agent_hub/prflow/live.py | `_status` | REST | `POST /repos/{o}/{r}/statuses/{sha}` | `prflow.live` 30 s, intent `status` | Once per intent; behind `hub_pr_live` (note 11) | WRITE; `status.hub` | Status `agent/hub` on the head | Not replaceable |
| H-72 | src/agent_hub/prflow/live.py | none | - | removed by #2801; was `_node` with `GET /repos/{o}/{r}/pulls/{n}` | - | - | - | `hub.core_pull.node_id` | - |
| H-73 | src/agent_hub/prflow/live.py | `_lifecycle` | GraphQL | `markPullRequestReadyForReview` (answers `pullRequest { headRefOid isDraft }`) or `convertPullRequestToDraft` | Intent `ready` or `draft_hold` of the mode `hub`: `prflow.ready` 10 s (#1939) | Once per intent (note 11) | WRITE; `pull.lifecycle` | Draft state; answered head checked | Not replaceable |
| H-74 | src/agent_hub/prflow/live.py | none | - | removed by #2801; was `_runs` with `GET …/actions/runs?head_sha=&per_page=100&page=` | - | - | - | `agent_hub.ghmirror.runs` | - |
| H-75 | src/agent_hub/prflow/live.py | `_posted` | REST | `POST …/actions/runs/{id}/cancel` | Intent `ci_cancel` | Once per active run; behind `hub_pr_live` (note 11) | WRITE; `actions.runs` | Cancel runs of a left head | Not replaceable |
| H-76 | src/agent_hub/prflow/live.py | `_posted` | REST | `POST …/actions/runs/{id}/rerun-failed-jobs` | Intent `ci_rerun` | Once per red light run; behind `hub_pr_live` (note 11) | WRITE; `actions.runs` | Re-run failed light checks | Not replaceable |
| H-77 | src/agent_hub/prflow/live.py | `_dispatch` | REST | `POST …/actions/workflows/{file}/dispatches` | Intents `ci_dispatch`, `ci_recover`; `records.outside_light` | Once per light workflow file; `prflow.dispatch`, `prflow.live` or `records.outside_light` (note 11) | WRITE; `actions.dispatch` | Start light checks | Not replaceable |
| H-78 | src/agent_hub/prflow/live.py | none | - | removed by #2801; was `_fork` with `GET /repos/{o}/{r}/pulls/{n}` | - | - | - | `hub.core_pull` and the mirror's `gh_pull` | - |
| H-79 | src/agent_hub/prflow/live.py | none | - | removed by #2801; was `_fork` with `GET …/pulls?state=open&head={owner}:{ref}&per_page=100` | - | - | - | the mirror's `gh_pull` | - |
| H-80 | src/agent_hub/prflow/live.py | none | - | removed by #2801; was `_changed_at` with `GET …/issues/{n}/events?per_page=100&page=` | - | - | - | the mirror's `gh_pull_event`; `core_branch.linear_since` for the base's pushes | - |
| H-81 | src/agent_hub/prflow/live.py | none | - | removed by #2801; was `_released` with `GET …/actions/runs/{id}` | - | - | - | none; the `403` is recorded as the refusal | - |
| H-82 | src/agent_hub/prflow/live.py | `_approve` | REST | `POST …/actions/runs/{id}/approve` | Intent `ci_approve` | Once per held run; behind `hub_pr_live` (note 11) | WRITE; `actions.runs` | Approve a fork's held runs | Not replaceable |
| H-83 | src/agent_core/github.py | `login_for_code` | REST | `POST {github_token_url}` (OAuth code exchange) | Person: `GET /auth/github/callback` | Once per sign-in | OAuth App client secret; not an API budget | The person's OAuth token | Immediate |
| H-84 | src/agent_core/github.py | `login_for_code` | REST | `GET {github_user_url}` (`/user`) | Person: `GET /auth/github/callback` | Once per sign-in | Person's OAuth token, core bucket | Login of the session | Immediate |
| H-85 | src/agent_core/github.py | `search_open_prs` | REST | `GET /search/issues?q=is:pr is:open …&per_page=50` | Person: `GET /api/prs` | Once per route call | Person's OAuth token, search bucket | Open pulls list of the legacy client | Minutes; display |
| H-86 | src/agent_core/github.py | `recent_issues_by_creator` | REST | `GET /repos/{o}/{r}/issues?creator=&state=all` | Person: `POST /api/assignments` | Per call × pages ≤ 100 | Person's OAuth token, core bucket | Recovery of an issue already created | Immediate |
| H-87 | src/agent_core/github.py | `create_issue` | REST | `POST /repos/{o}/{r}/issues` | Person: `POST /api/assignments` | Once per assignment | WRITE; person's OAuth token | The assignment issue | Not replaceable |
| H-88 | src/agent_core/github.py | `repository` | REST | `GET /repos/{o}/{r}` | Person: `POST /api/assignments` | Once per assignment | Person's OAuth token, core bucket | Repository facts for the assignment | Immediate |
| H-89 | src/agent_core/github.py | `issue` | REST | `GET /repos/{o}/{r}/issues/{n}` | `POST /api/assignments`, reply route, `GET /api/assignments` enrichment | Once per route call and per listed assignment | Person's OAuth token, core bucket | Issue state and assignees | Seconds to minutes |
| H-90 | src/agent_core/github.py | `add_assignees` | REST | `POST /repos/{o}/{r}/issues/{n}/assignees` | Person: `POST /api/assignments` | Once per assignment | WRITE; person's OAuth token | Assign the agent | Not replaceable |
| H-91 | src/agent_core/github.py | `issue_comments` | REST | `GET /repos/{o}/{r}/issues/{n}/comments?per_page=100` | Reply route and `GET /api/assignments` enrichment | Per call × pages | Person's OAuth token, core bucket | Thread of an assignment | Seconds to minutes |
| H-92 | src/agent_core/github.py | `create_issue_comment` | REST | `POST /repos/{o}/{r}/issues/{n}/comments` | Person: reply route | Once per reply | WRITE; person's OAuth token | The reply comment | Not replaceable |
| H-93 | src/agent_platform/githubapp.py | `describe` | REST | `GET /app` | Person: command `github connect --org --app-id` | Once per command | App JWT of the company App; no budget | App ID, slug and owner for the stored record | Immediate |
| H-94 | src/agent_platform/githubapp.py | `describe` | REST | `GET /users/{slug}[bot]` | Same command | Once per command | No credential, limit per address | Bot user ID | Immediate |
| H-95 | src/agent_platform/githubapp.py | `_installations` | REST | `GET /app/installations/{id}` or `GET /app/installations?per_page=100` | Same command | Once per named installation, else one list page | App JWT of the company App | Installations stored with the record | Immediate |
| H-96 | src/agent_platform/prwho.py | `github_author` | REST | `GET /repos/{o}/{r}/pulls/{n}` | Person: command `pr who`, only when no platform session made the pull | Once per command | No credential, limit per address | Author login in the answer | Immediate |
| H-97 | src/agent_hub/records/outside_read.py | `_read` | GraphQL | `outside_read.QUERY` (note 15) | `pulls.read` pass, switch `pull_records_outside_hub` | ≤ 5 rows per pass, ≤ 360 per hour (note 15) | Reader guard, GraphQL points (note 1) | The row's read in `hub.pull_record_pull` | 60 s busy, 30 min quiet |
| H-98 | src/agent_hub/automerge/release_hold.py | `_blocked` | REST | `GET …/rules/branches/main?per_page=100&page=` | Facts build of the release pull request into `main` of DFXswiss/agent while GitHub answers `blocked` (#2486) | Once per such build × pages ≤ `RULE_PAGES` 10 | Reader, core bucket, 304 free (note 1) | Fact `review_hold`: whether the missing review alone holds the merge | Minutes |
| H-99 | src/agent_hub/automerge/release_hold.py | `_blocked` | REST | `GET …/pulls/{n}/reviews?per_page=100&page=` | The same build, only once its approvals reach what the rules require (#2486) | Once per such build × pages ≤ 10 | Reader, core bucket, 304 free (note 1) | Fact `review_hold`: whether the newest approval is younger than `SETTLE_SECONDS` 120 s | Seconds after a review |
| H-100 | src/agent_hub/pulls/reader.py | `read_lists` | GraphQL | `Lists`: the content of the changed lists of test runs and response times by blob ID (note 17, #2784) | `pulls.read` pass, once H-10 named another blob ID | ≤ 12 per hour per repository with a list (`LISTS_SECONDS` 300) | Reader guard, GraphQL points (note 1) | The rows of `hub.core_list_row` | Minutes |
| H-101 | src/agent_hub/automerge/rules/migrations.py | `_listing` | REST | `GET …/contents/{parent of a series directory}` at the base, then `GET …/git/trees/{sha}` | Facts build of a pull that changes a migration | 2 per declared series per build | Reader, core bucket, 304 free (note 1) | Fact `migrations`: the file names of the base | Minutes |
| H-102 | src/agent_hub/automerge/rules/migrations.py | `_required` | REST | `GET …/git/blobs/{sha}` | The same build, for the new files of an ID series | Once per blob SHA, ≤ `MAX_NEW` 500, no ETag | Reader, core bucket, always counted (note 1) | The `-- requires:` lines per blob, kept without other content | Immutable |
| H-103 | src/agent_hub/automerge/rules/migrations.py | `_released` | REST | `GET …/contents/{series directory}/released.txt` at the base | The same build, when the pull renames a migration of the base | 1 per series with a rename | Reader, core bucket, 304 free (note 1) | Whether a repair moves a released file | Minutes |
| H-104 | src/agent_hub/prflow/cistatus.py | `StatusWriter.send`, `StatusWriter.post` | REST | `POST …/check-runs`, `PATCH …/check-runs/{id}` (note 26) | `prflow.ci_status` 15 s, an entry that changed (#2915) | About 6 per head, within the shared budget (note 11) | WRITE; DFX Agent App `run.display` | Check run `agent/light-checks` on the head | Not replaceable |
| H-105 | src/agent_hub/pulls/review_carry.py | `Reads.parents`, `Reads.only_lists` | REST | `GET …/git/commits/{sha}`; with one parent also `GET …/commits/{sha}` | Comparison of a new head with the reviewed one (ADR-2930), pass `pulls.read` | ≤ 2 per commit since, ≤ `MAX_STEPS` 20 commits | Reader, core bucket (note 1) | Parents and files of the branch's commits | Per commit, immutable |
| H-106 | src/agent_hub/pulls/review_carry.py | `Reads.compare`, `Reads.removed` | REST | `GET …/compare/{base branch or commit}...{sha}` | The same comparison | Four per merge, one per CSV commit or Markdown file the base dropped, one without a merge, one per proven head | Reader, core bucket (note 1) | Merge bases, own patches | Per merge, immutable |
| H-107 | src/agent_hub/pulls/review_carry.py | `Reads.text`, `Reads._blob` | REST | `GET …/contents/{path}?ref={sha}`; over 1 MB also `GET …/git/blobs/{sha}` | The same comparison, for a file whose text decides, never a CSV file | ≤ 6 per file, twice over 1 MB; one per `.gitattributes` text | Reader, core bucket (note 1) | Whether a change has one place or a conflict | Per commit, immutable |
| H-108 | src/agent_hub/pulls/review_carry.py | `Reads.entries` | GraphQL | `Entries`: `Commit.file(path){mode oid}` of the changed files at the commits of a merge or a CSV commit | The same comparison | One per 50 files (`FILES_PER_QUERY`) of each, and per 50 `.gitattributes` of a merge | Reader, GraphQL bucket | The mode and blob of each changed file | Per commit, immutable |
| H-109 | src/agent_hub/pulls/review_carry.py | `Reads.pull` | REST | `GET …/pulls/{n}` | The same comparison, only outside the core repositories | One per comparison | Reader, core bucket (note 1) | Whether it is open, its head, its base branch and the default branch | Seconds |
| H-110 | src/agent_hub/pulls/review_carry.py | `Reads.retargeted` | GraphQL | `RETARGETS`: `PullRequest.timelineItems` of the changes, forced pushes and deletions of the base branch | The same comparison, last, after the own changes of both heads | One per comparison | Reader, GraphQL bucket | Whether the base branch was ever changed or rewritten | Until the next change |
| H-111 | src/agent_hub/workflowruns/sender.py | `send` | REST | `POST …/actions/workflows/{file}/dispatches` | `workflowruns.send` for a stored start | Once per request, never retried | WRITE; `actions.dispatch` | Start a permitted workflow | Not replaceable |
| H-112 | src/agent_hub/workflowruns/sender.py | `send` | REST | `POST …/actions/runs/{id}/rerun-failed-jobs` or `…/rerun` | `workflowruns.send` for a stored re-run | Once per request, never retried | WRITE; `actions.runs` | Run a finished run again | Not replaceable |
| H-113 | src/agent_hub/measuring/writer.py | `Repository.standing`, `Repository.write`, `Repository.finish` | REST | Two branches, a commit (first pass), open pull, lists, blobs; writes of section 6 | `measuring.publish` 30 s: run, conflict; kept text (writes only) | ≤ 12 per pass, 6 h; refresh ≤ 13 per 10 min, 72 h | DFX Agent App `measuring.results` | Commit and pull request | Seconds |
| H-114 | src/agent_hub/measuring/sources.py | `SourceReader.link` | REST | `GET /repos/{o}/{r}/tarball/{sha}`, redirect not followed | `measuring.source` 5 s, a VM that waits (#3205) | Once per repository and group of waiting VMs | DFX Agent App `measuring.source` | The download links the VM gets | Seconds: a link ends after minutes |
| H-115 | src/agent_hub/automerge/hubfacts.py | `AppRead.merge_settings` | GraphQL | `repository { mergeCommitAllowed squashMergeAllowed rebaseMergeAllowed }` | Facts build, only when H-52 names no merge setting (a token without contents write, #3336) | Once per repository and `standing.STANDS_S` 300 s | Reader, graphql bucket | Fact `merge_methods` | Hours |
| H-116 | src/agent_hub/personacts/rights.py | `read` | REST | `GET /repos/{o}/{r}/collaborators?per_page=100&page=` | `personacts.rights` 120 s, named accounts only (ADR-3726) | Once per repository × pages ≤ `PAGES` 10, ≤ `REPOS_PER_PASS` 50 repositories per pass | Reader, core bucket, 304 free (note 1) | The role of each named account (`hub.github_right`) | ≤ `MAX_AGE` 15 min |
| H-117 | src/agent_hub/personacts/outside.py | `read` | REST, GraphQL | `GET …/pulls/{n}`, the list of H-116, the merge methods (`hubfacts.merge_methods`) | `personacts.pulls` 3 s, only named pull requests (ADR-3819, note 25) | Per named read or write (note 25), ≤ `PER_PASS` 10 per pass | Reader, core bucket | The facts, the methods and the role (`hub.person_pull`) | ≤ `MAX_AGE` 15 min |
| H-118 | src/agent_hub/prflow/checkrun.py | `CheckWriter.send` | REST | `POST …/check-runs`, `PATCH …/check-runs/{id}` | `prflow.run_checks` 15 s, a dispatched run that started or ended (ADR-3794) | Two per run, one for a run first seen after its end; within the shared budget (note 11) | WRITE; DFX Agent App `run.display` | The check run that shows the run | Not replaceable |
| H-119 | src/agent_hub/pulls/reader.py | `Reader._ancestry` | REST | `GET …/compare/{tip}...{commit}?per_page=1` | H-10, in the same read for the kept tip and the bases its first page left unanswered (ADR-695) | ≤ `heads.REST_MAX` 4 per read | Reader, core bucket (note 1) | Bases in the default branch (`hub.core_default_answer`) | Until a read breaks the chain |
| H-120 | src/agent_hub/cicontrol/definition.py | `Reader.at` | REST | `GET …/contents/.agent/ci.json?ref={sha}` | `cicontrol.plan` 5 s, a base commit it has not read (#4534) | Once per base commit and hub process | DFX Agent App `measuring.source` | The checks of a base | Never changes for a commit |
| H-121 | src/agent_hub/cicontrol/statuses.py | `ReportWriter.post` | REST | `POST …/statuses/{sha}` | `cicontrol.statuses`, by event or 5 s: a changed check or head whose name has a commit status (#4534, ADR-4550) | Per change of `agent/<check>` and `agent/ci`, never twice the same; none on another head | WRITE; DFX Agent App `status.hub` | The statuses the merge asks for | Not replaceable |
| H-122 | src/agent_hub/cicontrol/migrations.py | `Writer.post` | REST | `POST …/statuses/{sha}` | `cicontrol.migrations` 15 s, a head whose migrations fit and that has no such status (#4534) | Once per head | WRITE; DFX Agent App `status.hub` | The status `agent/migrations` | Not replaceable |
| H-123 | src/agent_hub/cicontrol/releases.py | `Opener.ahead`, `Opener.open` | REST | `GET …/compare/{base}...{head}?per_page=1`, `POST …/pulls` | `cicontrol.releases` 30 s, no open release pull request and two different commits (#4534) | Per pair of commits, again after 10 min | WRITE; DFX Agent App `pull.release` | The release pull request | Not replaceable |
| H-124 | src/agent_hub/automerge/hubfacts.py | `_tip` | REST | `GET …/git/ref/heads/{base}` | Facts build of a repository of `light.PLATFORM` (#4579) | Twice per build, at first and at its last read | Reader, core bucket, 304 free (note 1) | The commit at which the definition of the checks is read | Now: a push may change the definition |
| H-125 | src/agent_hub/cicontrol/statuses.py | `ReportWriter.send` | REST | `POST …/check-runs`, `PATCH …/check-runs/{id}` | `cicontrol.statuses`, by event or 5 s: a changed check or head, a run a device left (ADR-4550) | Four per name and head, one per change of words; budget of note 11 | WRITE; DFX Agent App `ci.checks` | The check runs `agent/<check>` and `agent/ci` | Not replaceable |
| H-126 | src/agent_hub/automerge/hubfacts.py | `_left_out`, `_tip`, `_jobs_of` | REST | `GET …/contents/{path}?ref={sha}`, `GET …/compare/{sha}...{head}`, `GET …/git/ref/heads/{branch}`, a run's jobs | Facts build of a skipped run (note 27) | Once per commit or run, ref ≤ 4 per build | Reader, core bucket; ref 304 free (note 1) | Whether the base deleted the workflow | Now: a push may change it |
| H-127 | src/agent_hub/automerge/basestate.py | `state` | REST, GraphQL | H-124; two `GET …/compare/{a}...{b}`, `GET …/git/commits/{head}`; for 300 files the directories | Facts build of a pull of the hub's own accounts (#4680) | Per build: ≤ 3, 1 more per 20 directories | Reader, core and graphql bucket (note 1) | What the base changed (`base_state`) | Until the next merge |
| H-128 | src/agent_hub/merging/base_writer.py | `sender` | REST | `PUT …/pulls/{n}/update-branch` with `expected_head_sha` | `merging.execute` 10 s, a finished pull that is behind in a file of its own (#4680) | Once per head and base tip, ≤ 3 in a row until a push | WRITE; DFX Agent App `pull.base` | The base merge; its new head comes by the delivery | Not replaceable |
| H-129 | src/agent_hub/pulls/mergebase.py | `read` | REST | `GET …/compare/{base}...{head}?per_page=1` without ETag | `pulls.ready` pass, `mergebase.read_due` (#5140) | Once per head and new start; ≤ 5 heads per pass | Reader, core bucket, always counted (note 1) | The merge base the check runs beside (`hub.ci_head.base_sha`) | Per head |
| H-130 | src/agent_hub/records/outside_ci.py | `_trees` | GraphQL | `outside_ci.QUERY`: the workflow files of head, base and default branch | After H-97, an open head without any check (#5492); with each build of note 16 | Once per H-97, ≤ 1 per 5 min; once per build | Reader guard, GraphQL points (note 1) | Whether a workflow runs for it (`no_ci`) | 5 min per head, branch and base |
| H-131 | src/agent_hub/records/outside_ci.py | `_states` | REST | `GET …/actions/workflows?per_page=100` | With H-130 | As H-130 | Reader, core bucket (note 1) | The disabled workflows and those without a file | As H-130 |
| H-132 | src/agent_hub/dfx_app/reader_app.py | `actions_enabled` | REST | `GET …/actions/permissions` | After H-130, where a workflow would run or that did not read | As H-130 | Reader, core bucket; DFX Agent App `actions.settings` | Whether Actions is on in the repository | As H-130 |
| H-133 | src/agent_hub/records/outside_order.py | `_open` | GraphQL | `outside_order._query`: the states of the named pull requests | After H-97, a `Merge order` that names one without a row (#5492) | One per repository named, ≤ 5 per H-97 | Reader guard, GraphQL points (note 1) | Whether an earlier pull request is open (`after_unmerged`) | With each H-97, 5 min while open |

Notes:

1. The reader identity is the DFX Agent App installation, role `reader`, operation `pulls.read`, with one token per repository (`ScopedReaderApp`), when `AGENT_HUB_DFX_APP_*` and the core organization are set.
   Otherwise it is the reader App installation token narrowed to `READ_PERMISSIONS`.
   The hub never starts with both.
2. In reader-App mode each job keeps its own client: the pull reader (shared with the facts build, the carry and the scope), `glance.stages` and `centralbuilds.loop`, so three tokens.
3. H-06 and the head-read variant of H-08, H-09 and H-13 send nothing while the switch `head_read_installation` of `src/agent_hub/features.json` is off.
4. In the mode of the shared provider there are two `Scope` objects, the process scope and the merge executor's own (`merging/jobs.py` `wire`), each reading every 300 s.
   After an answer that may lack a further installation's repositories (ADR-2842), and after a failed one, a scope reads again after `INSTALLED_RETRY_SECONDS` 30 s.
   Until every named further installation had a definite answer since the start or a refusal, each of these reads asks for them as well (H-06a).
5. `Reconcile` asks `rateLimit`, `databaseId`, `isPrivate`, `defaultBranchRef`, `issues.totalCount` and `guardFile` (every `GUARD_SECONDS` 600).
   On page one `defaultBranchRef` carries at most 17 `compare(headRef:)` fields: the tip the hub kept and at most `heads.BASES_PER_READ` 16 bases of the merge owners' proofs (`agent_hub.automerge.heads`, ADR-695 addendum of 2026-12-30), none once GitHub showed that it takes no commit there (then H-119).
   A page one that fails with them is asked once more without them, so a reconciliation sends at most one page more.
   Per listed branch it asks `oid` and `statusCheckRollup{state contexts}`.
   Per pull it asks `number title isDraft state createdAt updatedAt baseRefName headRefName headRefOid mergeable reviewDecision author labels comments.totalCount statusCheckRollup.state`.
6. `Pull` adds `baseRefOid merged mergedAt closedAt changedFiles fullDatabaseId mergedBy`, `allComments{databaseId createdAt body author}` and the head's `contexts`.
   A context is a `CheckRun` with its suite, app and workflow name, or a `StatusContext`.
7. A pull is due (`hubfacts._DUE`) when it is open in a coordinated repository and named by an open task link not set `off`, by a coordinator task or by a live merge request, or when a measuring run wrote it (`_MEASURED`, #4486), or, while `records_decide` is on, when its current head has a review record (`_RECORDED`, #2501).
   Since #3586 the open release pull request `staging` -> `main` of DFXswiss/agent is due without any of these (`_RELEASE`), with the rank of a live merge request.
   There is at most one, and a fork's `staging` is built once: one more pull request that is built when it changes and after `REBUILD_S`, whose unchanged rebuilds send nothing or conditional requests as below.
   It must also have no facts row, a moved head, a `changed_at` after the build's `source_read_at`, or a build older than `REBUILD_S` 300.
   Before #2576, at most `PER_PASS` 5 builds ran per pass of 1 s.
   Amended on 2026-12-24 (#2576): a pass builds the changes first, up to `URGENT_PER_PASS` 24, then up to `PER_PASS` 24 of all, `CONCURRENT` 4 builds at once, each taking the next due pull when it starts.
   A pull that cannot be merged as it is ages after `REBUILD_UNMERGEABLE_S` 480 instead of `REBUILD_S` 300.
   Amended on 2026-12-26 (#2864 and its follow-up): a pull with two clean reviews, or with a clean Review 1 where Review 2 follows the merge, whose build is older than `RENEW_S` 420 takes turns with the mere changes of others; the number of builds stays.
   One that cannot be merged as it is and did not change is due only after `REBUILD_UNMERGEABLE_S` 480.
   While the guard is slow (below `SLOW_BELOW`), one build reads at a time and only changes are built.
   The builds read in the lane `read` of the hub's meter, REST (resource `core`) except the merge settings of H-115 (resource `graphql`), and the floors of the executors' lanes do not hold them; only the guard's `PAUSE_BELOW` and GitHub's rate limits do.
   Amended on 2026-12-24 (follow-up of #2576): with the client of the one App of DFX Agent, whose requests are synchronous, one build reads at a time (`hubfacts.at_once`), and each call of `build_due` starts new builds for at most `PASS_S` 30 s.
   The code-bearing answers fixed by their own SHAs - the commits and comparisons of two SHAs (H-35, H-37, H-38, H-41, H-48, H-51) - are kept across passes without any patch (`hubfacts.SETTLED`).
   They are counted reads without an ETag; a rebuild of a head that did not move now sends none of them.
   The two comparisons of H-54 name the base branch, not a SHA, so no answer of them is kept, and every build of a coordinator pull that GitHub reports as conflicting sends them while the switch `coordinator_base_merge` is on: the first always, the second only after the first answered (`basemerge.overlap`).
   A rebuild of a head that did not move thus sends none of the kept reads again, but still the reads of H-54 and GitHub's own file list where the comparison of the files did not read or did not fit (below).
   Amended on 2026-12-26 (#3054): the files of a pull (H-16, H-33, H-46) come from the comparison of its base's and its head's SHA, read once per pair and then kept as paths, states, SHAs and counts, without any code (`hubfacts.AppRead._pull_files`).
   GitHub's own list is read as before, one counted read per page of 100 entries and rebuild (three for 300 entries).
   It is read for a fork and for `COMPARE_FILES` 300 counted files or more, where no comparison is asked for the files (since #4289 exactly 300 as well).
   It is also read where the comparison does not read, does not give as many files, added and deleted lines as GitHub names for the pull, or has 300 entries or more, which may be cut, also for fewer counted files (a type change is two entries and one file).
   The comparison of the same pair that H-51 asks only for the merge base takes no file from its page and is asked whatever the count.
   Amended on 2026-12-26 (#3054): the check runs, statuses and workflow runs of the head (H-20 to H-24, H-26, H-29, H-30) of a draft come from the mirror's rows while these are current (`agent_hub.automerge.heldchecks`): the mirror's own rules, a reconciliation of the reader at most `RECONCILED_S` 120 s old and the same state and counts as the reader stored.
   A pull that is no draft, a draft with two clean reviews or a live merge request, and GitHub's merge commit are read from GitHub as before, so no merge is decided on them.
   Amended on 2026-12-26 (#3054): a file a repository does not have (H-18, H-19, H-36, H-45, H-50) answers `404`, which has no ETag and was one counted read per rebuild.
   It is kept (`hubfacts.AppRead._file`): at a commit's SHA for good, once GitHub gave that commit after the `404`; at a branch as long as the listing of its directory, a conditional request, does not name it.
   A listing of `LISTING_MAX` 1000 entries may be cut, so the file is asked for as before.
   Amended on 2026-12-31 (#4601): `.agent/ci.json` at a commit's SHA is missing for good only at a second `404`, at least `hubfacts.DEFINITION_SETTLES_S` 30 s after the first (`hubfacts.AppRead._defines`), with no request in between.
   The file is read at the base's tip, and also at the recorded base only while a status or a check run of the App that did not pass stands on a name the tip does not define (`hubfacts._heavy`); a commit's file is kept, so this costs one request per recorded base.
   So a repository without the file costs at most two counted reads of it and one of the commit for each tip of the base.
   `REVIEW.md` (H-36) is read at that tip too, and where it is missing there also at the recorded base (`guard_reviews.guard_reviews`): one read of the file and at most one of the commit (H-37) per recorded base, both kept.
   Measured in `tests/platform/hub/automerge/test_hubfacts_requests.py`.
   Amended on 2026-12-27 (#3107): `hubfacts.SETTLED` also keeps git trees and files and directories at a commit's SHA, and keeps of a commit or a comparison only what the rules read.
   After a push to the base the comparison of a pull (H-16, H-33, H-41, H-46) comes from the kept one and the comparison of the two bases, one counted read for all pulls of the base (`hubfacts._rebased`).
   The repository and the rules of a branch (H-15, H-52, H-53 and the reads of H-56) are shared by all builds for `standing.STANDS_S` 300 s, or until a delivery of `standing.EVENTS`.
   A file or directory of a branch (H-18, H-19, H-36, H-45, H-50) is shared by all builds while the tip of the branch is proven and the same (`agent_hub.automerge.standing`).
   Measured in `tests/platform/hub/automerge/test_hubfacts_standing.py`.
   The comments (H-32), reviews (H-43) and timeline (H-34) of the pull, the checks of its head and merge commit (H-20 to H-24, H-26, H-29, H-30) and the read for a moved head (H-14) come from the mirror (`agent_hub.automerge.mirrored`).
   That holds for every pull, not only a draft, while the conditions of ADR-2939, "Requests of a build", prove the mirror complete; else GitHub is asked.
   A build within about 65 seconds of a change of the pull asks its comments, reviews, timeline, the workflow runs of the head and the checks of the merge commit, until the ledger compared that time.
   Within the same time after a check, a status or a workflow run of the head it asks the head's workflow runs (H-24, H-26, H-29), and each list of its checks the mirror holds empty.
   A commit the mirror holds only a workflow run of is always asked at GitHub.
   Since #4451 a build whose head may lack a lost delivery of a check asks the check runs, statuses and workflow runs of the head: 5 counted requests more on an ordinary head whose workflow runs the ledger had proven, 2 more where it had not.
   A loss since the opening of the pull also takes the proof of its comments, reviews, timeline and merge commit, as before #4451: 11 more than a build the ledger had proven whole.
   Without the ledger the workflow runs of a draft's head are asked as well (`agent_hub.automerge.heldchecks`).
   The activity of the head's branch (H-47) is asked once per head and then kept, and the annotations (H-25) once per ended check run.
   Since [ADR-3478](../adr/3478-review-1-then-the-light-checks-then-the-heavy-runs.md) (amended on 2026-12-28) the build also asks those of the ended job `platform tests` of a head of a repository whose merge rule asks for it (`verified_rows`), which hold the verdict on the rows of its heavy runs (`agent_hub.automerge.heavyrows`).
   Where a job that passed names no verdict, it reads the workflow file at the head as well, once per head (`GET …/contents/.github/workflows/platform-pr-check.yml?ref={sha}`).
   Where that file has the check, the job is a copy of a partial re-run; there, and with several runs of the workflow at one head, the build lists the job's attempts (`GET …/commits/{sha}/check-runs?check_name=&filter=all&status=completed`) and reads the annotations of its original and of the other runs, at most `READS` 10 each.
   For a run in a later attempt than its first it does so always, and asks once for the jobs of that attempt (`GET …/actions/runs/{run_id}/attempts/{n}/jobs`), since a check run names no attempt.
   It asks the same for a run that ended in its first attempt without the job, unless it was cancelled or never started.
   For a job of that name in a check suite that belongs to no run it read, and that names no other app than GitHub Actions, it asks for the run of that suite (`GET …/actions/runs?head_sha=&check_suite_id=`), at most `READS` 10 suites for each of the two lists.
   Measured in `tests/platform/hub/automerge/test_mirrored.py`: a build again with nothing changed sends one request instead of 14.
   A due pull whose inputs did not change is not built at all and sends no request (`agent_hub.automerge.unchanged`, measured in `test_hubfacts_unchanged.py`), except once in `WHOLE_S` 3600 s.
   Amended on 2026-12-27 (#3487): a Ready that changed nothing but the draft keeps the facts without a build (`agent_hub.automerge.readied`, measured in `test_readied.py`): usually with 4 requests, one read of the pull (H-14) and the check runs, statuses and workflow runs of its merge commit.
   When GitHub made another merge commit at the Ready, those three are asked of both, so 7 requests; the hub's own rows prove them only once the ledger looked about 65 seconds beyond the Ready.
   Only a merge state `unstable` adds the checks of the head.
   Since #4477 a Ready of a head that may lack a lost delivery of a check is built whole, with the requests of a build after such a loss.
   A Ready during a rebuild of the mirror is built whole as well, also without a loss, with the requests of a build that asks GitHub.
   Every other Ready costs what it did.
   While GitHub names no merge state for a pull that is no draft, every build and every such Ready reads it again after each of `MERGEABLE_WAITS`; before, only `pulls.ready` did.
   Still without one, the pull is built again up to 4 times (`told.AGAIN_S`), and since 2026-12-28 then every 30 s up to 10 times more (`told.STEADY_S`, `told.STEADY_TRIES`), as GitHub sends no event when it has computed the merge state: at most 10 builds more per pull and event, until the ordinary rebuild after 300 s takes over.
   A delivered GitHub review, and while the comments decide an edited or deleted comment, makes the pull due at once (`handoff.OUTDATED`): one build more when the reader's read then changes the row too.
   A pull request outside the core repositories is never due here: it has no row of `hub.core_pull`, and its facts come from H-97 alone (#2531).
8. `release_gate` calls `check_lists` for the head a second time in the same build; the second call is a conditional request of the same address.
   `_own_runs` (ADR-4550) reads the head's runs of one name with `check_name=agent/ci&filter=all`, one request more per build and never from the mirror.
   It does so only where the head lists a check run `agent/ci` of the platform's App.
   For a name `agent/<check>` it does so only where the newest run listed, or one listed without an ID, is `cancelled`, since a run replaced long ago may have ended last (`_newest_reported`).
   Since #4629 a green status beside a run of the App that did not pass costs that list of the name and `GET …/commits/{sha}/statuses` until the App's newest one (`_outlived`), for `agent/<check>` and `agent/migrations`.
   A migration the hub cannot judge itself costs the second list alone (`_own_success`).
9. `gate_passes` returns true before any request unless `gated` is passed, and `hubfacts._gate_holds` never passes it.
   `checks_of` and `head_statuses` in `gate.py` are reached only from there.
10. The writer identity is the DFX Agent App with the operations `merge.read`, `merge` and `merge.workflows` through `HubTokens`, or the reader App's own installation with `writer=yes`.
    H-64 and H-65 ask for WRITE (operation `merge`) for a head whose kept facts rule out a change below `.github/workflows/`, whatever the merge method, and for WORKFLOWS (operation `merge.workflows`) first for every other head (fact `changes_workflows`, `executor.scoped`, `github_writer._chosen`, ADR-1759 section 3).
    Only when GitHub refuses a call with WRITE and names the missing permission `workflows` does H-64 or H-65 go exactly once more with WORKFLOWS, at the same pinned head (`github_writer._again`); an unclear answer never does.
    Only GitHub's `message` as a string counts, and only when the whole message is GitHub's wording of that refusal (`github_writer.workflows_refusal`); a quoted or embedded one does not.
    An answer of H-65 whose every error is that refusal and that carries no enqueue data is GitHub's definite refusal and is followed by no H-63 (`github_writer.enqueue_refused_for_workflows`); every other error of H-65, also a refusal beside enqueue data, another error or a malformed item, is read once and never sent again, so H-63 goes at most twice per attempt.
    The token of the write with WORKFLOWS is asked where it is sent, also again after a `401`; a lasting refusal of it there (GitHub's `422`, never its `403`) ends the request `refused` with `workflows_permission_missing`, and nothing is sent.
    A token of WORKFLOWS is never kept (`dfx_app.provider.UNKEPT`, and `InstallationTokens` alike): each H-64 or H-65 with WORKFLOWS, and each send of it after a `401`, costs one exchange (H-07, or H-02 on the organization's own installation), taken right before it; no other write and no read costs one more, and no request path waits for it.
    Amended in the follow-up of #4357: on the organization's own installation every other token of the writer is kept at most `KEPT_SECONDS` 300 s after its exchange (before: 1800 s).
    So in the normal case H-02 exchanges such a token once per repository and permission set per 300 s while the executor asks for it, and not at all while it asks nothing; a token with WORKFLOWS is still exchanged once per write and never kept.
    A writer that works for a whole hour costs 12 exchanges of H-02 per repository and permission set in the normal case instead of 2, 10 more an hour for each, on the App's own bucket.
    Corrected after Review 2 of #4390, as 12 is no upper bound: each of these causes costs exchanges on top, all on the App's own bucket and none in a request path.
    Early expiry: a kept token is exchanged again once less than `TOKEN_EXPIRY_MARGIN` 300 s is left before the expiry GitHub named, and a token given with no more than that left is refused and kept not; no bound of its own, at most one exchange per ask of the executor.
    Eviction after a `401`: the writer drops the token and asks once more (`github_writer._call`), one exchange per such answer, at most one per call of H-62 to H-66.
    A failed exchange keeps nothing; corrected after Review 2 of #4420, its bound depends on where it fails and what follows.
    The first token of an attempt (WRITE, or WORKFLOWS refused only for now): the request goes back `unwritten` without an attempt, looked at again after `executor.RECHECK_SECONDS` 60 s, so at most one per permission set and look, 60 an hour per request.
    WORKFLOWS refused for good (`not_granted`): `github_writer._lacking` asks WRITE once (`_granted`), then the request ends `refused` with `workflows_permission_missing`, or a head not known goes on with WRITE; at most two exchanges, once per attempt.
    WORKFLOWS refused for good and WRITE refused as well: `_lacking` raises the refusal, and the executor puts the request back `unwritten` without an attempt (`executor._run`, `_back`), looked at again after `RECHECK_SECONDS` 60 s; two exchanges per look, so at most 120 an hour per request, until a token comes or the request is cancelled (Review 2 of #4431).
    The token of the one write more (`_again`) refused only for now: the write ends `unclear`, which costs an attempt, so at most `executor.MAX_ATTEMPTS` 3 per request.
    A failed token of the read after an unclear answer (`executor._retried`): `_unread` puts it back with an attempt after 60 s, and after `MAX_ATTEMPTS` 3 it ends `failed`, so at most 3 per request.
    A late answer: a token past its age or expiry bound where it is published, also after waiting for the lock, is dropped and followed by at most one fresh exchange per ask, and a second late one is `unreachable` (Review 2 of #4390 and of #4420).
    WORKFLOWS: one exchange per write that asks for it, one more after its `401` (above), and one more after a late answer; a second late one is `unreachable`, a refusal only for now, bounded as above.
    No executor pass asks GitHub anything about them, which saves the up to 12 reads an hour of H-02a, and a writer that writes nothing costs none.
    A merge call's answer with those words beside a sign of a merge (`merged`, a commit SHA) is `unclear`, and an error of H-65 with those words on another field or of another type is no refusal (`github_writer._merge_signs`, `_enqueue_refusal`).
    Every answer of H-64 and H-65 has one class before any other branch (`github_writer.merge_class`, `enqueue_class`): an unclear one adds no write, only the reads named below.
    The grant of `workflows` adds no request: at each pass the job `dfx_app.verify` takes it from the verifications it keeps, and auto-merge then orders only its own links refused before that verification again, each with the usual H-64 or H-65 (`automerge.granted`).
    Where the hub watches the grant (`merging.policy.grant_watched`, the shared provider) no new facts of the same head order it again while the permission is missing, also when the base moves (`store.LACKING_FACTS`): only a new head or a newer verification that shows the grant does; with the organization's own installation as the writer new facts do.
    Such a refusal never stops a link (Review 1 of #4332 at 36cf67d7), so a GitHub that keeps refusing while its verifications say `write` costs at most 12 attempts per hour per head, each 3 to 6 calls (no read after the refusal), at most 72 per hour per head.
    H-66 changes no file and always asks for WRITE.
    The hourly formulas (section 5) count calls: a call answered `401` drops its token and sends once more (`github_writer._call`), so every call is at most 2 sends.
    Each look of an enqueued request, at most once per `RECHECK_SECONDS` 60, sends H-62 once and then H-63 at most once (`executor._look`), so up to 120 calls of the two per hour for one enqueued request.
    A merge attempt that is a retry reads up to three times: H-62 before the retry (`merged_at`), H-63 before its enqueue (`_enqueue`) and to settle it (`_settled`).
    No refusal sends H-62 (Review 2 of #4187 at 515e2272, KONZEPT E-93): one that may hide a merge is decided by the hub's synced facts (`hub.core_pull`, `hub.gh_pull`, `executor._MERGED_KNOWN`); a first attempt whose direct merge GitHub answers merged reads none, so the minimum is 0.
    A dequeue GitHub does not confirm keeps the request in the queue and is tried again at its next look, at most once per `RECHECK_SECONDS` 60; each attempt sends H-63 once, H-66 once, H-63 once more after an error or an answer that does not name the removed entry, and H-62 after a confirmed one, so at most 3 reads of H-62 and H-63.
    `AppWriter` has no rate guard and only maps GitHub's rate-limit answers to `unclear` or `rate_limited`.
11. Since #2801 (2026-12-26) the hub's start sets `live.WRITER` to the full writer `prflow.full_writer` while the switches `hub_pr_orchestration` and `hub_pr_live` are on and the one App of DFX Agent is configured.
    Before it no code bound the path of `prflow.live`; without the switch or the App `live.run_pass` still sends nothing.
    `prflow.live` sends each intent once and shares one budget with `prflow.ci_status`, `prflow.dispatch` and `prflow.ready`: `PACE_BURST` 20 requests at once and one more every `PACE_SECONDS` 10 s.
    That is at most 20 + 3600 / 10 = 380 requests an hour of the one hub process, plus the rest of the last write; only the last two jobs never wait for it (ADR-1661).
    Amended on 2026-12-28 (#3766): within that budget H-104 goes to the heads whose checks ended first, then to those whose checks run, then to those that wait, the one due longest first; the number of requests stays.
    Amended on 2026-12-28 (ADR-3794): `prflow.run_checks` takes its room for H-118 from the same budget, so the number of requests an hour stays.
    Amended on 2026-12-30 (ADR-4550): so do `cicontrol.statuses` for H-121 and H-125 and `cicontrol.migrations` for H-122, which had no budget before; without room a pass ends, and the next one begins with the check runs that ended.
    That is less than 5 percent of the installation's 7,850 an hour; the planner plans at most `plan.STATUS_LIMIT` 100 statuses per head.
    Amended on 2026-12-24: #2441 constructs `GitHubWriter` in `prflow.dispatch` for H-77 alone, over E2 with the role `coordinator`, while the switch `records_decide` is on (section 1, callers of E2).
    Amended on 2026-12-24: #2549 constructs `GitHubWriter` in `records.outside_light` for H-77 alone, over E2 with the role `coordinator`, while the switch `pull_records_outside_hub` acts.
    Amended on 2026-12-24: #2531 sets `live.WRITER` at the hub's start while the switch `pull_records_outside_hub` is on and `hub_pr_live` is off, with a writer that writes H-73 alone (`prflow.ready_writer`, every other kind refused before a call); with the switch off nothing sets it.
    The switch is the default predicate of `ready_writer.register` (keyword `wanted`); a later caller may pass its own, and the other conditions stay.
12. Every REST read of the reader client is a conditional request keyed by path and parameters (`ETAGS_MAX` 4096 addresses).
    A `304` costs no budget, except for the reads with `keep=False`: H-42, H-58, H-60, H-102, H-105 (`Reads.only_lists` alone), H-106, H-107, H-109 and H-129.
    Amended on 2026-12-22 (#2101): each client keeps at most 32 MiB of answers (`ETAGS_MAX_BYTES`) and no single answer over 1 MiB (`ETAGS_MAX_ANSWER_BYTES`).
    No answer that carries code - a comparison, a pull request's files, a commit with its files, a git blob (`github_app.carries_code`) - is kept or read with its ETag, so each such read costs budget; the configuration files at a ref stay kept.
13. `agent_core` is the legacy hub with its own entry point `agent-core` (`pyproject.toml`).
    The code is complete, but nothing in these trees says whether it is still deployed.
14. The provider's roles `coordinator` and `approval` (`status.hub`, `actions.*`, `pull.lifecycle`, `pull.comment`, `approval.check`) have no caller in `src/agent_hub`.
    Amended on 2026-12-26: `status.hub` has one, the job `prflow.ci_status` (H-104, #2915).
    Amended on 2026-12-28: `run.display` has two, the jobs `prflow.ci_status` (H-104) and `prflow.run_checks` (H-118, ADR-3794).
    Only `reader`, `heads.read` and the writer role are used.
    Amended on 2026-12-23: #2319 gives the role `coordinator` its first caller, the job `pulls.page_link` with the operation `pull.text` (section 1, callers of E2).
    Amended on 2026-12-24: #2531 gives the operation `pull.lifecycle` a caller behind the switch `pull_records_outside_hub`, the writer `prflow.ready_writer` (H-73).
    Amended on 2026-12-26: #2801 gives `status.hub`, `actions.dispatch` and `actions.runs` a caller behind the switch `hub_pr_live`, the writer `prflow.full_writer` (H-71, H-75 to H-77, H-82), and `pull.lifecycle` the same one (H-73).
    Amended on 2026-12-26: #2889 adds the operation `status.release` with its one caller, the job `release.records` (section 1, callers of E2).
    Amended on 2026-12-27: #3152 adds the operation `measuring.results` with its one caller, the job `measuring.publish` (section 1, callers of E2).
    Amended on 2026-12-27: #3205 adds the operation `measuring.source` of the role `reader` with its one caller, the job `measuring.source` (section 1, callers of E2).
    Amended on 2026-12-30: #4534 adds the operation `pull.release` of the role `coordinator` (metadata and contents read, pull requests write) with its one caller, the job `cicontrol.releases`; it takes only the two release pairs with their fixed title (`dfx_app.release_pull`).
    Amended on 2026-12-30: ADR-4550 adds the operation `ci.checks` of the role `coordinator` (metadata read, checks write) with its one caller, the job `cicontrol.statuses`; it takes only the names the CI controller reports (`dfx_app.ci_checks`).
    Amended on 2026-12-31: #4680 adds the operation `pull.base` of the role `coordinator` (metadata read; contents, pull requests and workflows write) with its one caller, the job `merging.execute`; it sends only H-128 (`dfx_app.base_take`).
    Amended on 2027-01-02: #5492 adds the operation `actions.settings` of the role `reader` (metadata and administration read) with its one caller, the read of H-97; it sends only H-132.
15. The read budget of H-97 (#2549): the pass of 1 s takes at most `PER_PASS` 5 rows, so without a further bound it could send 18,000 reads an hour.
    `HOUR_MAX` bounds H-97 to 360 requests in any hour of the hub process, whatever the number of rows; a row that does not fit waits for the next room, the oldest read first.
    The budget is kept in the memory of each process (`Budget`): it bounds the one reader of one hub process and starts empty after a restart, so two hub processes reading with the same installation would each have their own 360.
    A row is read at most once per `READ_SECONDS` 60 s, and that often only while it is busy: a Ready or a start of its light checks waits, or its head, its records or the facts read changed within `RECENT_SECONDS` 30 min.
    While the checks of its head are pending its next read is `PENDING_SECONDS` 5 min away; otherwise it is `QUIET_SECONDS` 30 min after the last one, so 100 quiet open pull requests cost 200 requests an hour.
    A closed row and one `out_of_scope` are read again every `QUIET_SECONDS`, never sooner, until they have not changed for `RECHECK_SECONDS` 7 days; an `out_of_scope` row sends no request at all.
    A refusal of Ready that a newer read may change makes its row due for the next pass, never sooner than `READ_SECONDS` after its last read.
    `tests/platform/hub/contexts/test_outside_read_budget.py` holds the hour's bound and the intervals.
    `outside_read.QUERY` reads the guard file, the state, the draft, the head and its branch, the base (#2598), whether GitHub can merge it, the checks and the draft events; the read keeps `state`, `facts`, `read_at` and `read_due_at` of `hub.pull_record_pull`.
    Since [ADR-4405](../adr/4405-a-review-record-follows-the-true-head-and-an-admins-task-may-give-it.md) the read also keeps the head it names; a verdict that waits for the head or moves it asks for no read and moves no row's turn.
    A row whose build of its head waits for the merge without a hold counts busy (#2598), so a retarget is read within a minute; it adds no request beyond the 360 an hour.
    Since #5492 a read of a head without any check brings at most H-130, H-131 and H-132 with it, and one that waits for an earlier pull request no row names at most five of H-133.
    So they follow the 360 an hour: at most 360 each of H-130 to H-132, and in practice one each per 5 minutes, head, branch and base.
    A build of note 16 of such a head asks the three once more, never from memory: at most 30 each an hour beside them.
    GitHub's delivery that a pull request was closed or reopened makes its row and those that wait for it due at once (`outside_ended`), within `PER_PASS` and the 360 an hour; it adds no other request.
    The Actions setting of H-132 is a source without an event: none of GitHub's webhook events names a change of it.
    The fastest way that remains is the read: with each H-97 of such a head, at most 5 minutes old, and anew with each build, so no merge rests on an older answer.
16. The builds outside the core list (#2558): the reader's pass builds the facts of at most `outside_merge.PER_PASS` 1 pull request outside the core list, and at most `outside_merge.HOUR_MAX` 30 in any hour of the hub process.
    Only a row whose last read of H-97 names it open, no draft, green (or without a check where GitHub can show none, #5492) and mergeable, with a clean Review 1 and Review 2 record of its head, is built, again only once the row changed or its build is older than `hubfacts.MAX_AGE_S` 600 s.
    A row never built goes first, then the oldest build; a build held for good (`held:release_base`, `held:person`, since #2687 `held:stage`, and since #3178 `held:asked`), or one whose merge request waits, runs or merged, is built again only once the row changed, and a row out of scope spends no build (#2598).
    Since #3178 a head whose request ended without the merge is built again for its age until nothing is open any more, within the same 30 builds an hour.
    Each build is the requests of H-14 to H-56 of one build of a core pull request, mostly conditional, so they add at most 30 builds an hour to B.
    Amended on 2026-12-26 (#3032): these builds share `hubfacts.SETTLED` with those of note 7, so a rebuild of a head that did not move sends none of its counted reads of commits and comparisons.
    `tests/platform/hub/contexts/test_merge_outside_hub.py` holds the hour's bound.
17. The lists of test runs and response times (#2784): the first page of `Reconcile` (H-10) also asks the blob ID of both files on `develop` and `staging`, which adds no request.
    Since #3245 it asks the tree ID of the folder of entries beside each file as well, and `Lists` reads the entries of a changed list with its file, in the same requests.
    Since #4536 it does the same for the `production-values.csv` beside a list of response times: its blob ID on the first page, its text with a changed list that has a folder, in the same requests.
    H-100 reads the content of all changed files of a repository in one query, at most every 300 s, so six repositories with a list add at most 72 requests an hour.

## 3. Timers and constants

| Name | File | Value | What it paces |
|---|---|---|---|
| `PASS_SECONDS` | `pulls/reader.py` | 1.0 s | Job `pulls.read`: reconcile, queue reads, facts builds, carry, scope |
| `RECONCILE_SECONDS`, `SLOW_RECONCILE_SECONDS` | `pulls/github_app.py` | 60 s, 300 s | Reconciliation period per repository, spread evenly |
| `SLOW_BELOW`, `PAUSE_BELOW` | `pulls/github_app.py` | 1000, 200 points | Guard: stretch the reconciliation, or stop every query until the reset |
| `HOLD_SECONDS`, `MAX_WAIT_SECONDS` | `pulls/github_app.py` | 60 s, 24 h | Hold after a rate-limit answer without a time; cap of a named time |
| `GUARD_SECONDS` | `pulls/reader.py` | 600 s | The `guardFile` part of H-10 |
| `LISTS_SECONDS` | `pulls/reader.py` | 300 s | H-100 per repository (#2784) |
| `INTERVAL_SECONDS`, `RETRY_FIRST`, `RETRY_MAX` | `prflow/cistatus.py` | 15 s, 30 s, 15 min | H-104 (#2915) |
| `INTERVAL_SECONDS`, `RETRY_FIRST`, `RETRY_MAX`, `SETTLED`, `TRIED_FOR` | `prflow/runchecks.py` | 15 s, 30 s, 15 min, 2 min, 1 h | H-118 (ADR-3794) |
| `STATUS_SECONDS`, `AGAIN`, `GIVE_UP`, `SELDOM`, `FORGOTTEN` | `cicontrol/jobs.py`, `cicontrol/statuses.py` | 5 s, 60 s, 1 h, 1 h, 15 days | H-121, H-125 (ADR-4550) |
| `PATIENCE`, `TRIED_FOR`, `PAGE` | `cicontrol/checkruns.py` | 1 h, 1 h, 100 | H-125 (ADR-4550) |
| `SETTLED` | `ghmirror/cireports.py` | 2 min, and the mirror proves it: before a creation without an answer goes out again | H-125 (ADR-4550, #4670) |
| `MERGEABLE_DELAYS` | `pulls/reader.py` | 2, 4, 8, 16, 30 s, then 30 s | Re-read of a pull while `mergeable` is `UNKNOWN` |
| `OVERTAKEN_READS` | `pulls/reader.py` | 3 | Answers one read of a pull asks for at once while its base moves under each of them (#4884) |
| `TAKE` | `pulls/reader.py` | 100 | Queue keys read per pass |
| `DEFAULT_MIN_INTERVAL`, `DEFAULT_BOUND` | `pulls/queue.py` | 3.0 s, 10,000 | Minimum gap between two reads of one key; queue size |
| `CHECK_EVERY` | `pulls/handoff.py` | 30.0 s | Throttle of check-event reads per pull |
| `JWT_SECONDS`, `TOKEN_RENEW_SECONDS`, `TOKEN_EXPIRY_MARGIN_SECONDS` | `pulls/github_app.py` | 540 s, 3000 s, 300 s | H-01 |
| `TIMEOUT_SECONDS`, `ETAGS_MAX`, `MAX_BODY_BYTES` | `pulls/github_app.py` | 20 s, 4096, 8 MiB | Every reader request; size of the ETag cache |
| `INSTALLED_SECONDS`, `INSTALLED_RETRY_SECONDS`, `MAX_INSTALLED` | `github_access.py` | 300 s, 30 s, 1000 | H-02, H-03, H-08, H-09 |
| `KEPT_SECONDS` | `github_access.py` | 300 s | Every kept token of `InstallationTokens`, from its exchange (follow-up of #4357; before: `TOKEN_RENEW_SECONDS` 1800 s) |
| `INTERVAL_SECONDS`, `DELAY_SECONDS` | `dfx_app/jobs.py` | 300 s, 20 s | H-04 to H-06 |
| `VERIFY_SECONDS`, `RENEW_MARGIN_SECONDS` | `dfx_app/provider.py` | 600 s, 300 s | Staleness of the verification; renewal of H-07 |
| `REBUILD_S`, `MAX_AGE_S`, `PER_PASS` | `automerge/hubfacts.py` | 300 s, 600 s, 24 (5 before #2576) | Facts builds H-14 to H-56 |
| `REBUILD_UNMERGEABLE_S`, `URGENT_PER_PASS`, `CONCURRENT` | `automerge/hubfacts.py` | 480 s, 24, 4 | Facts builds H-14 to H-56 (#2576) |
| `FILE_PAGES`, `CHECK_PAGES`, `WORKFLOW_PAGES`, `PAGE` | `automerge/hubfacts.py` | 30, 10, 10, 100 | Page bounds of H-16, H-22, H-24 |
| `COMPARE_FILES` | `automerge/hubfacts.py` | 300 | A comparison page this long may be cut; only a shorter one stands in for the files, H-16, H-33, H-46 (note 7) |
| `STANDS_S`, `SETTLES_S`, `RECONCILED_S` | `automerge/standing.py` | 300 s, 10 s, 120 s | How long shared answers of a repository stand, and what proves a branch's tip (note 7) |
| `PROJECTED_S`, `DRAFTS_MAX`, `PAGES_MAX` | `automerge/hubfacts.py`, `automerge/mirrored.py` | 2 s, 50, 20 | Wait for the projector, and the draft events and pages of a list taken from the mirror (note 7) |
| `WHOLE_S`, `SEEN_MAX` | `automerge/unchanged.py` | 3600 s, 4096 | Longest time without a whole build, and the builds remembered (note 7) |
| `MERGEABLE_WAITS`, `DRAFTED_MAX` | `automerge/hubfacts.py`, `automerge/readied.py` | 1, 1, 1 s, 4096 | Re-reads of H-14 while `mergeable` is null, and the drafts remembered for their Ready (note 7) |
| `LISTING_MAX` | `automerge/hubfacts.py` | 1000 | Entries from which a directory's listing no longer proves a file missing (note 7) |
| `RECONCILED_S` | `automerge/heldchecks.py` | 120 s | Oldest reconciliation beside which the mirror's checks of a draft are taken (note 7) |
| `COMMENT_PAGES`, `FILE_PAGES` | `automerge/rules/guard.py` | 20, 30 | H-32 to H-34 |
| `STATUS_PAGES`, `APPROVAL_PAGES` | `automerge/rules/policy.py` | 100, 10 | H-21, H-20 |
| `RULE_PAGES` | `mergepolicy/inputs.py` | 10 | H-55, H-98 |
| `READS`, `WORKFLOW_PAGES` | `coordinator/checks.py` | 10, 10 | H-25, H-26 |
| `PASS_SECONDS`, `PER_PASS` | `coordinator/carry.py` | 30.0 s, 5 | H-57 to H-60 |
| `PER_PASS`, `RETRY_SECONDS` | `pulls/mergebase.py` | 5, 30 s | H-129 |
| `PASS_SECONDS`, `TAKE`, `RECHECK`, `HORIZON` | `glance/check.py` | 150 s, 5, 30 min, 90 days | H-12 |
| `INTERVAL_SECONDS` | `centralbuilds/jobs.py` | 60 s | H-13 |
| `INTERVAL_SECONDS`, `DELAY_SECONDS` | `release/jobs.py` | 30 s, 20 s | H-61 |
| `PULLS_PER_PASS`, `MAX_AGE` | `release/facts.py` | 20, 180 s | H-61 |
| `RIGHTS_SECONDS`, `REPOS_PER_PASS`, `PAGES`, `MAX_AGE` | `personacts/jobs.py`, `personacts/rights.py` | 120 s, 50, 10, 15 min | H-116 |
| `PULLS_SECONDS`, `PER_PASS`, `AGAIN` | `personacts/jobs.py`, `personacts/outside.py` | 3 s, 10, 10 s | H-117 |
| `INTERVAL_SECONDS`, `DELAY_SECONDS` | `merging/jobs.py` | 10 s, 30 s | H-62 to H-66 |
| `RECHECK_SECONDS`, `LEASE_SECONDS`, `MAX_ATTEMPTS`, `BASES_PER_PASS` | `merging/executor.py` | 60 s, 120 s, 3, 20 | Looks at enqueued requests; attempts; bases per pass |
| `LIVE_INTERVAL_SECONDS`, `LIVE_LIMIT`, `PAGES` | `prflow/live.py` | 30 s, 100, 10 | H-71, H-75 to H-77, H-82 (note 11) |
| `PACE_BURST`, `PACE_SECONDS` | `prflow/live.py` | 20, 10 s | The same rows, H-104, H-118, H-121, H-122 and H-125: together at most 380 requests an hour (#2801, note 11) |
| `INTERVAL_SECONDS`, `MAX_ATTEMPTS` | `prflow/ready.py`, `operations/readying.py` | 10 s, 3 per head | H-73 for the hub's own Ready and its `draft_hold` (WP-29b, #1939) |
| `MEMO_SECONDS` | `records/outside_ci.py` | 300 s | H-130 to H-132 (#5492) |
| `REPOS_MAX` | `records/outside_order.py` | 5 | H-133 (#5492) |
| `READ_SECONDS`, `PER_PASS`, `EVENTS_MAX` | `records/outside_read.py` | 60 s, 5, 30 | H-97 (#2531) |
| `QUIET_SECONDS`, `RECENT_SECONDS`, `HOUR_MAX` | `records/outside_read.py` | 30 min, 30 min, 360 per hour | The read budget of H-97 (#2549, note 15) |
| `PENDING_SECONDS`, `RECHECK_SECONDS` | `records/outside_read.py` | 5 min, 7 days | The read budget of H-97 (the review findings of #2549, note 15) |
| `INTERVAL_SECONDS`, `LIMIT` | `records/outside_write.py` | 10 s, 20 | H-73 for a Ready outside the core list (#2531) |
| `PER_PASS`, `HOUR_MAX` | `records/outside_merge.py` | 1, 30 per hour | H-14 to H-56 of a pull request outside the core list (#2558, note 16) |
| `INTERVAL_SECONDS`, `LIMIT` | `records/outside_merge.py` | 10 s, 20 | Job `records.outside_merge`: asks E4, no request to GitHub (#2558) |
| `PASS_SECONDS`, `PASS_LIMIT` | `webhooks/relay.py` | 1.0 s, 500 | Relay of stored deliveries (no request to GitHub) |
| `GITHUB_REQUEST_TIMEOUT`, `GITHUB_PAGE_SIZE`, `GITHUB_RECOVERY_PAGE_LIMIT` | `agent_core/github.py` | 20 s, 100, 100 | H-86 to H-92 |
| `TIMEOUT_S` | `agent_platform/githubapp.py`, `agent_platform/prwho.py` | 30 s, 5 s | H-93 to H-96 |

## 4. What already uses deliveries

The route `post_delivery` (`webhooks/routes.py`) only verifies and stores a delivery (`store.store_raw` into `hub.github_delivery_raw`).
The job `webhooks.relay` (`relay.run_job`) then calls `pulls.handoff.hand_off_safely` for the eleven events of `deliveries.EVENTS`.
After the commit, `handoff.enqueue` puts the reads into `queue.QUEUE`.
Every other event is stored and handed to no reader.

Each event with its handler in `pulls/handoff.py`, what it writes from the payload alone and the read it still queues:

- **`pull_request`, every action** (`_pull_request`):
  - Written: number, title, author, draft, labels, state (`merged`), base, head, head SHA, merger and the four times.
  - Written: `mergeable_current` false on a new head or base or a reopen (#4884), the CI from `hub.core_check` and the title's task link.
  - Queued: the pull, reason `pull_request`.
- **`pull_request_review`, `pull_request_review_comment`** (`_review`):
  - Written: nothing.
  - Queued: the pull, reason `review`.
- **`issue_comment` of a pull** (`_comment`):
  - Written: nothing.
  - Queued: the pull, reason `comment`.
- **`check_suite` `completed`** (`_check`):
  - Written: one row of `hub.core_check`, and the CI rollup is computed again.
  - Queued: every open pull with that head, reason `check`.
- **Any other `check_run`, `check_suite` or `status`** (`_check`):
  - Written: one row of `hub.core_check`, and the CI rollup is computed again.
  - Queued: an open pull with that head only when its CI state changed, at most once per `CHECK_EVERY` 30 s, reason `check`.
- **`push` to a listed branch** (`_push`):
  - Written: the branch's head and CI.
  - Queued: the branch, reason `push`.
- **`push` to any branch** (`_push`):
  - Written: `mergeable_current` false on the open pulls into it, since #4601 also where the hub does not list the branch.
  - Written: the number of the branch's newest move, `hub.core_base_move`, also while the repository is not listed (#4884).
  - Queued: every open pull into it (reason `base_moved`) and every open pull with that head branch (reason `push`).
- **`issues`** (`_issues`):
  - Written: nothing.
  - Queued: the repository, reason `issues`.
- **`workflow_run`, `ping`:** no handler, nothing written, nothing queued.

What each queued read fetches:

- A `pull` key runs H-11, the full `Pull` query.
  The code gives the reason only for `pull_request`: "the fields its payload lacks" (`queue.REASONS`).
  From the query and the hand-off's `NEW_PULL` defaults those fields are `mergeable`, `reviewDecision`, the head's check contexts with workflow names, the comment count and the comment bodies the reader parses for A38 reviews.
- For `review` and `comment` the payload's comment body is not used at all.
  The read fetches every comment again to count Review 1 and Review 2.
- For `check` the read fetches the contexts again to get the workflow name of each run (`checkSuite.workflowRun.workflow.name`).
  The hand-off says it cannot write that name for suites ("a gap of ADR-1137, kept on purpose").
- For `base_moved` and `mergeable` the read exists only for `mergeable`, retried by `MERGEABLE_DELAYS` while GitHub answers `UNKNOWN`.
  Where the base moved while the answer was on its way, the read asks again at once, up to `OVERTAKEN_READS` answers in all, and then queues the pull without a delay (#4884, `Reader.read_pull`).
- For `outdated` the hub's reader orders the read itself (`Reader._ask_again`): an answer took back a result it knows.
  It runs a minute after the last read, at most three times without news or without an answer, then every ten minutes until an answer settles the result.
  Where a run was seen with two results whose ends have no order, it goes on every ten minutes until the head changes, also once an answer settled the run (`Answer.unordered`).
  What is awaited stands in `hub.core_pull_awaited` (`Reader._recall`): after a start the hub's reader reads each such pull once more at once.
  A process that takes the reconciliation over takes it up when the repository is next due, and reads the pull where its stored CI still differs from what is awaited (`Reader._judged`).
- A `repo` or `branch` key runs H-10, a full reconciliation of the repository (`Reader._read`): every page of its open pulls.
  For an `issues` event that is only to get `issues.totalCount`.
  For a push to a listed branch that is only to get the branch's head and contexts.
  Where it finds a listed branch at another head than the kept one (a lost or late delivery), it reads every open pull into it once more in the same pass (#4601), as a delivered push would.

Deliveries do not feed the facts build directly.
A delivery moves `hub.core_pull.changed_at`, which makes the pull due (note 7).
The build then repeats all of H-14 to H-56, mostly as conditional requests.

## 5. Requests per hour

Symbols:

- R: the readable listed repositories.
- P: the pages of open pulls per repository (open pulls divided by 100, rounded up, at least 1).
- D: the pulls due for facts (note 7).
- B: the facts builds per hour.

From the code, B is at least 12 × D (`REBUILD_S` 300) plus one per recorded change of a due pull.
Before #2576, B was at most 18,000 (`PER_PASS` 5 × 3,600 passes of 1 s); that bound no longer holds.
Amended on 2026-12-24 (#2576): B is 12 × the due pulls that can be merged as they are plus 7.5 × those that cannot (`REBUILD_UNMERGEABLE_S` 480), plus one per recorded change.
At most `CONCURRENT` 4 builds read at once, so at most 4 of their requests are in flight.
Amended on 2026-12-24 (follow-up of #2576): B is at most `hubfacts.at_once` × 3,600 divided by the seconds of one build, 4 with the reader App's client and 1 with the client of the one App of DFX Agent.
A rebuild of a head that did not move sends none of the commit and comparison reads of note 7 again, only the files of its pull, one counted read per rebuild.
Amended on 2026-12-26 (#3054): also the files of its pull are no longer read again, and a rebuild of a draft while its checks run reads none of the lists of its head (note 7).
Amended on 2027-01-01 (Review 2 of #5132): this holds for the reads that `hubfacts.SETTLED` keeps, not for GitHub's own file list of a fork or of a pull whose comparison does not read or does not fit (note 7), which every rebuild reads again.
Nor does it hold for the comparisons of H-54: every build of a conflicting coordinator pull sends up to two of them while `coordinator_base_merge` is on, the second only after the first answered.

### Formulas

| Rows | Formula from the code |
|---|---|
| H-01 | 1.2 per hour × clients (3 in reader-App mode) |
| H-02, H-03 | 12 per hour × (1 exchange + pages); the writer's H-02 12 per hour per repository and permission set, plus note 10 |
| H-02a | 0 (removed by the follow-up of #4357; was at most 12 per hour) |
| H-04, H-05 | 12 per hour each |
| H-06 | 0 while the switch `head_read_installation` is off |
| H-07 | About 1.1 per hour × (operation, repository) pairs in use, plus 1 per request with `merge.workflows` (note 10) |
| H-08, H-09 | 12 per hour × scopes (2 in the mode of the shared provider) × (1 exchange + pages) |
| H-10 | 60 per hour × R × P (12 per hour × R × P when slow), plus the reconciliations of note 15 |
| H-11 | (Pull deliveries after coalescing + reconcile differences + `mergeable` retries) × pages |
| H-12 | 24 passes per hour × ≤ 5 pulls × ≤ 5 queries = ≤ 600 per hour |
| H-13 | 60 per hour × rules in force (mostly 304) |
| H-14 to H-56 | B × the count per build of the inventory table; B includes ≤ 30 builds per hour outside the core list (#2558) |
| H-45 | `build_due` calls × counted paths, without the `.github` `404` since 2026-12-22, plus the listing's `200`s (note 19) |
| H-42 | Once per new baseline blob SHA |
| H-57 to H-60 | ≤ 120 passes per hour × ≤ 5 tasks × (2 per run head + 1; 3 for the scope) |
| H-61 | 120 per hour × open release pulls |
| H-62, H-63 | 120 per hour × enqueued requests + 0 to 4 per merge attempt + ≤ 3 per dequeue attempt, × ≤ 2 sends (note 10) |
| H-64, H-65 | ≤ 3 attempts per merge request × ≤ 2 each (one more after a refusal naming `workflows`) × ≤ 2 sends (note 10) |
| H-66 | One per dequeue attempt, ≤ 60 per hour per stopped enqueued request until it is out of the queue, × ≤ 2 sends (note 10) |
| H-71, H-73, H-75 to H-77, H-82 | One per intent, workflow file or run; ≤ 100 intents per pass of 30 s (note 11) |
| H-72, H-74, H-78 to H-81 | 0 (removed by #2801) |
| H-83 to H-92 | One per call of the named legacy route |
| H-93 to H-96 | One per command |
| H-100 | ≤ 12 per hour × repositories with a list, 0 while no list changes |
| H-101, H-103 | Builds of pulls that change a migration × (2 per series, plus 1 per series with a rename), mostly 304 |
| H-102 | Once per blob SHA of a new migration |
| H-104 | About 6 per head of an open pull request: Review 1 ordered, runs, checks started, queued, run, ended; ≤ 18 per minute |
| H-105 to H-110 | Once per head whose clean review names an earlier head; per pass ≤ 5 in and 5 outside the core repositories |
| H-111, H-112 | One per request a user's agent stored, ≤ 20 per pass of 5 s |
| H-113 | ≤ 12 per finished measuring run: one per repository and night, and those started by hand |
| H-114 | ≤ 1 per measuring VM and repository it needs |
| H-115 | About 12 per hour and repository that hides its settings, no bound (note 24) |
| H-116 | 30 per hour × repositories × pages, at most 1,500 repository reads per hour; unchanged pages answer `304` |
| H-117 | One per named read, ≤ 1 per person and pull request in 10 s, ≤ 10 per pass (note 25) |
| H-118 | 2 × dispatched runs on such heads, 1 × check runs no row names, within the 380 per hour of the shared budget (note 11) |
| H-119 | ≤ 4 per reconciliation, only for the kept tip and bases its first page left unanswered (none while GitHub answers them) |
| H-124 | 2 × builds of B of `light.PLATFORM`; one counted per base move and client, else `304` |
| H-125 | 4 × (checks + 1) per head, one per further change of words, within the 380 per hour of the shared budget (note 11) |
| H-126 | 2 per commit of a base or default branch, 1 per head and commit, 1 per run left out, ≤ 4 ref reads per build (note 27) |
| H-127 | ≤ 3 × the builds of B of pulls of the hub's own accounts, 1 more per 20 directories only from 300 files on |
| H-128 | One per base merge, each with one exchange of H-07 (`workflows` is never kept); for a merge owner H-105 to H-108 too |
| H-129 | One per head of `light.PLATFORM` the hub checks and per new start; one more per 30 s while GitHub names none |
| H-130 to H-132 | ≤ 1 each per H-97 of an open head without any check and per build of it (note 16); H-132 not where no workflow runs |
| H-133 | ≤ 5 per H-97 of an open pull request whose text names an earlier one without a row |

Notes to the formulas:

15. H-10 also runs one full reconciliation per `issues` delivery and per push to a listed branch, at least 3 s apart per key.
16. H-11 is bounded by 1,200 reads per hour per pull (the queue's interval of 3 s).
17. A steady rebuild of H-14 to H-56 is almost all `304`.
18. In H-57 to H-60 each task is judged once per head.
19. H-45 since 2026-12-22, ahead of package S6 of ADR-2032 (which later replaces this read by the mirror; the row's verdict stays `c-event` for S6, this change only removes the counted `404` until then).
    Before, every `build_due` call with a build of a repository that keeps its rule in the root or in `docs/` began with the counted `404` of `.github/CONTRIBUTING.md`, and again after `MEMO_S`.
    The urgent builds and the other builds of a reader pass each read through their own `hubfacts.AppRead`, which keeps the `404` for its builds (`MEMO_S`, #2076), and the reader's ETag cache never keeps a `404`.
    Now the listing of `.github` at the same ref decides whether that path is asked; while the listing is unchanged and its entry is kept (`ETAGS_MAX` 4096 addresses, least recently used out first, keyed by path and parameters), it answers `304`.
    The listing's counted `200`s are one per (repository, base) after each change under `.github`, after each new token whose `ETag` GitHub does not match, and after the entry was pushed out of the cache.
    A repository without `.github` keeps one counted `404` per `build_due` call and again after `MEMO_S` (the listing's); a listing that fails, is no list, has 1,000 entries or has an entry that is no object or whose `name` is no string asks the path as before.

24. H-115 is one request per `standing.STANDS_S` 300 s in a steady hour.
    More are sent when builds that find no kept answer ask at once, after a failed read, which is not kept, after a delivery of `standing.EVENTS` and after a restart.
25. H-117 reads only pull requests that a person with a proven account named (ADR-3819).
    It reads once per named read, once per write whose read is over 30 s old, and again while GitHub computes.
    Each read brings the pages of H-116 and the merge methods with it.
    The repository's settings and the rules of the base are judged apart from the same answers, so no request is sent twice for it.
    A read GitHub does not answer is made once more at once, but not after a throttle.
26. H-104 sends `POST …/statuses/{sha}` with the operation `status.hub` for a head whose entry is a commit status from before ADR-3794, until its next push.
27. H-126 is sent only by a build of a head with a skipped run no list names (ADR-695, addendum of 2026-12-31); any other head costs nothing.
    It reads the listing of `.github/workflows` once per commit of the base, and only where the workflow is gone the comparison, once per head and commit, and `.github/pr-guard.json`, once per commit.
    Where the default branch is not the base, it reads the listing once per commit of that branch too, after all of these.
    The tip is read at first and, where a run was left out, again at the end: at most two reads per build, four where the default branch is not the base, each `304` while the branch stands.
    Such a build also asks GitHub for its last answer of the pull request (H-14) where the deliveries would stand for it.
    A listing or configuration GitHub does not find costs one more read of it and one of the commit.
    A comparison that does not read or does not fit GitHub's figures of the pull request is not kept, so each further build of the head asks for it once more (`UNFIT`): at most four soon after an event, then one per rebuild.
    A pull request with 300 files or more asks for none.
    Where all of that lets the run go, the build reads the jobs of each workflow run of the suite (`GET …/actions/runs/{run_id}/attempts/{n}/jobs?per_page=100`), usually one.
    The answer that proves the check runs to be jobs is kept, so it is one read per run and attempt; one that does not, also one that is not whole by its `total_count`, is asked again by each further build of the head, like the comparison.
    A finished build that read the listing of another default branch is renewed without a request while the proven tips of both branches stand; before, it was built in full each time.

### Figures in the repository

The figures of ADR-1137 section 3 are the ADR's own estimates, not measurements:

- H-10: about 280 open pulls in 8 repositories are about 10 pages a minute, 1,800 points per hour.
- H-11: about 16 points per push, 960 points per hour at 60 pushes, 300 points per hour for comments and reviews and 300 for the merge state.
- H-10 and H-11 together: 3,360 points per hour at a busy hour and 4,320 at 120 pushes.
- H-12: at most 600 points per hour (also the docstring of `TAKE` in `glance/check.py`).

No other row has a figure in the repository.
The measured figures found concern devices or deliveries, not the hub's own requests:

- About 5,000 counted requests an hour on the App installation on 2026-12-21, from `hub.github_budget_count` (ADR-1937 section 1).
- 11,246 to 76,049 deliveries stored per day from 2026-12-15 to 2026-12-21, from `hub.github_delivery_count` (ADR-1937 section 2).
- The installation's limit of 7,850 per hour spent three times on 2026-12-15 (ADR-1316).
- 6,750 counted requests in 35 minutes on 2026-12-12 (ADR-1051).

### Needed production figures

- **The hub's requests overall:** no counter exists.
  A new counter in `GitHubApp._send` and `DfxAppProvider._exchange` by path class and status (`200` or `304`) would close the gap.
- **The hub's share of the shared installation:** GitHub's `remaining` in `hub.github_budget_word` minus the device counts in `hub.github_budget_count` for the same identity and window gives an upper bound.
- **R and P (H-10):** the first query below.
- **Queue reads (H-10, H-11):** `hub.github_delivery_count` per event and hour, and the rows of `hub.core_pull_change` per hour by `cause` (`read`, `reconcile`, `delivery`).
- **D (H-14 to H-56):** the second query below.
  B needs a counter, because the row is overwritten on every build.
- **H-13:** the number of rules `store.to_read` returns per pass.
- **H-61:** the third query below.
- **H-62, H-63:** the fourth query below.
- **Reader failures:** the counter `agent_hub_pulls_read_failures_total{code}` and the log line `pulls.read repo=… failed`.

```sql
-- 1: R and P, the open pulls per listed repository
SELECT r.full_name, count(*) FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id
 WHERE p.state = 'open' AND r.unlisted_at IS NULL GROUP BY 1;
-- 2: D, the pulls whose facts were built in the last rebuild period
SELECT count(*) FROM hub.core_pull_facts WHERE built_at > now() - interval '5 minutes';
-- 3: the release pulls read in the last minute
SELECT count(*) FROM hub.release_fact WHERE read_at > now() - interval '1 minute';
-- 4: the merge requests that wait in a merge queue
SELECT count(*) FROM hub.merge_request WHERE enqueued_at IS NOT NULL AND state = 'queued';
```

## 6. Writes

All writes are rows of the inventory table; none can be replaced by a delivery.

- **Merge executor** (live while the switch `merge_executor` of `src/agent_hub/features.json` is on):
  - H-64: `PUT …/pulls/{n}/merge`.
  - H-65: `enqueuePullRequest`.
  - H-66: `dequeuePullRequest`.
  - H-128: `PUT …/pulls/{n}/update-branch`, the base merge of a finished pull that is only behind (#4680).
- **Live writes of the pull request orchestration** (live while the switch `hub_pr_live` of `src/agent_hub/features.json` is on, `prflow.full_writer`, #2801):
  - H-71: the commit status `agent/hub`.
  - H-73: the mutation to ready or to draft; since #2531 sent behind the switch `pull_records_outside_hub` (`prflow.ready`, `records.outside_write`).
  - H-75: cancel a run.
  - H-76: re-run failed jobs.
  - H-77: workflow dispatch.
  - H-82: approve a fork's run.
- **The entry of the light checks** (#2915, `prflow.ci_status`):
  - H-104: the check run `agent/light-checks`; the commit status of that name only for a head that has it from before ADR-3794.
- **The check runs of dispatched runs** (ADR-3794, `prflow.run_checks`):
  - H-118: one check run per run, created at its start and ended at its end; one whose creation came through late is ended too.
- **The checks of the hub's CI controller** (#4534, ADR-4550, `cicontrol.statuses`, `cicontrol.migrations`):
  - H-125: the check runs `agent/<check>` and `agent/ci`, one per phase, and the end of those a device's controller left.
  - H-121: the commit statuses of these names, only where one stands on the head already.
  - H-122: the commit status `agent/migrations`.
- **Legacy hub:**
  - H-87: create an issue.
  - H-90: add assignees.
  - H-92: create a comment.
- **Token exchanges** (a `POST`, but no change of a repository's state): H-01, H-02, H-07, H-08 and the OAuth exchange H-83.

No call site in these trees writes a comment on a pull request, a label or a webhook redelivery; since ADR-3794 H-104 and H-118 write check runs, since ADR-4550 also H-125.
The provider's allow-list (`WRITES` in `dfx_app/provider.py`) names `pull.comment` and `approval.check`, but nothing calls them.
Amended on 2026-12-23: #2319 adds the write `PATCH …/pulls/{n}` of the text of a pull request with exactly the field `body` (operation `pull.text`, job `pulls.page_link`, behind the switch `pull_page_link`), after one read of the same pull request (section 1, callers of E2).
Amended on 2026-12-26: #2889 adds the write `POST …/statuses/{sha}` of the results of the two reviews of a release (operation `status.release`, job `release.records`; section 1, callers of E2).
Amended on 2026-12-27: #3152 adds the writes of the commit, the branch and the pull request of a measuring run (operation `measuring.results`, job `measuring.publish`; section 1, callers of E2).

## 7. Verdict per row

The verdict of every row of the inventory table under ADR-2032 sections 3.3, 3.6 and 5, decided from what the answer is used for.
The codes: `a` replaced completely, `b` replaced except for a read on a stated interval or at a stated trigger, `c-event` read once after an event, `c-key` read once per immutable key, `c-content` content transfer, `c-token` token exchange, `write` and `none` (no code reaches this call site at this commit).
A row of the legacy hub or of the command line tool has the verdict of its kind and is not planned, as its cell "Read that remains" says.
`a (conditional)` is `a` once the comparison of package S4 confirmed the named assumption; until then the read stays.
The packages are those of ADR-2032 section 9; `-` means the row stays unchanged.

| ID | Verdict | Fact comes from | Read that remains | Package |
|---|---|---|---|---|
| H-01 | `c-token` | No delivery; a token is issued | One exchange per token lifetime | - |
| H-02 | `c-token` | No delivery; a token is issued | One exchange per token lifetime | - |
| H-02a | `none` | Removed by the follow-up of #4357 | None; the exchange of H-02 every 300 s judges the grant | - |
| H-03 | `b` | `installation`, `installation_repositories`, `installation_target`, `repository` | One reconciliation read per hour | S5 |
| H-04 | `c-token` | No delivery; the identity proof of a token | Unchanged: the identity proof before a token, 12 an hour by the job | - |
| H-05 | `c-token` | No delivery; the identity proof of a token | Unchanged: the identity proof before a token, 12 an hour by the job | - |
| H-06 | `c-token` | No delivery; the identity proof of a head read token | Unchanged: the identity proof before a token, 12 an hour by the job | - |
| H-07 | `c-token` | No delivery; a token is issued | One exchange per token lifetime; per use for `merge.workflows` | - |
| H-08 | `c-token` | No delivery; a token is issued | One per hour, with H-09 | S5 |
| H-09 | `b` | `installation`, `installation_repositories`, `repository` | One reconciliation read per hour | S5 |
| H-10 | `b` | Every event the projector writes; `issues` for the open issue count | The anchor reconciliation (note 20): 60 s, then 900 s (O-1); the issue count is a field of it | S7 |
| H-11 | `a + b + c-event` | `pull_request`, `issue_comment`, `check_run`, `check_suite`, `status` | Merge state per head and base; `reviewDecision` is a field of the anchor reconciliation (note 22) | S7 |
| H-12 | `a + c-key` | `push` (branch head, commit lists), `pull_request` closed (merge commit) | The kept compare gives the count; the base tip among the head's known commits only proves not behind | S8 |
| H-13 | `a` | `push`, `create`, `delete` | None | S8 |
| H-14 | `a + c-event` | `pull_request` every action | Merge state once per head and base after a `push` | S8 |
| H-15 | `a` | `repository` and the repository object of every payload | None | S8 |
| H-16 | `c-key` | No delivery lists the files | Once per head and base, kept | S6 |
| H-17 | `c-event` | `push` to the default branch that names the path | Once after such a push; the parsed result is kept | S6 |
| H-18 | `c-event` | `push` to the default branch that names the path | Once after such a push; the parsed result is kept | S6 |
| H-19 | `c-event` | `push` to the base branch that names one of the two paths | Once after such a push; the parsed result is kept | S6 |
| H-20 | `a (conditional)` | `check_run` (name, app, status, conclusion) | Stays until the comparison of S4 shows the deliveries carry the runs of other Apps (V1) | S8 |
| H-21 | `a (conditional)` | `status` (context, state, sender) | Stays until the comparison of S4 shows the sender equals the creator (F9) | S8 |
| H-22 | `a (conditional)` | `check_run`, `check_suite` of the head and of the merge commit | Stays until the comparison of S4 shows the deliveries carry the runs of other Apps (V1) | S8 |
| H-23 | `a` | `status` | None | S8 |
| H-24 | `a` | `workflow_run` | None | S8 |
| H-25 | `c-key` | No delivery carries annotations | Once per finished check run, kept | S6 |
| H-26 | `a` | `workflow_run` (attempt, conclusion) | None | S8 |
| H-27 | `a` | `pull_request` every action | None | S8 |
| H-28 | `a` | `repository` and the repository object of every payload | None | S8 |
| H-29 | `a` | `workflow_run` | None | S8 |
| H-30 | `a (conditional)` | `check_run` | Stays until the comparison of S4 shows the deliveries carry the runs of other Apps (V1) | S8 |
| H-31 | `none` | No code reaches it: the hub never passes `gated` | None; it would be `a + c-event` (pull and checks, the gate file of the base) | - |
| H-32 | `a` | `issue_comment`; the A38 review record is parsed at projection | None after the import of note 22 | S8 |
| H-33 | `c-key` | No delivery lists the files | The kept read of H-16 | S6 |
| H-34 | `a` | `pull_request` actions `converted_to_draft`, `ready_for_review`, `reopened`, `edited` | The import reads the timeline of every open pull request once (note 21) | S8 |
| H-35 | `c-key` | No delivery carries the committer time of every commit | Once per commit, kept | S6 |
| H-36 | `c-key` | No delivery; the file is read at a commit | Once per base commit, the parsed result kept | S6 |
| H-37 | `c-key` | No delivery | Once per commit, kept | S6 |
| H-38 | `c-key` | No delivery lists a comparison's files | Once per pair of commits, kept | S6 |
| H-39 | `c-key` | No delivery carries a tree | Once per tree, kept | S6 |
| H-40 | `b` | `member`, `team`, `membership`, `organization` | Read at the approver's delivery, then every 300 seconds and at a membership event | S8 |
| H-41 | `c-key` | No delivery carries a commit's parents and files | Once per commit, kept | S6 |
| H-42 | `c-key` | No delivery carries a blob | Once per blob, only the verdict kept | S6 |
| H-43 | `a` | `pull_request_review` | None | S8 |
| H-44 | `b` | `member`, `team`, `membership`, `organization` | Read at the approver's delivery, then every 300 seconds and at a membership event | S8 |
| H-45 | `c-event` | `push` to the base branch that names the path or a path under `.github` (note 19) | Once after such a push; the parsed result is kept (2026-12-22: stays for S6, note 19) | S6 |
| H-46 | `c-key` | No delivery lists the files | The kept read of H-16 | S6 |
| H-47 | `a` | `push` (the ref, `after` and its time) | None | S8 |
| H-48 | `c-key` | No delivery carries the committer time of every commit | The kept read of H-35 | S6 |
| H-49 | `c-key` | No delivery; the files are read at a commit | Once per commit and path, the parsed result kept | S6 |
| H-50 | `c-key` | No delivery; the file is read at a commit | Once per commit, the parsed result kept | S6 |
| H-51 | `c-key` | No delivery names a merge base | Once per pair of commits, kept | S6 |
| H-52 | `b` | The repository object of every payload | A field of the anchor reconciliation's repository query | S8 |
| H-53 | `c-event` | `repository_ruleset`, `branch_protection_rule`, `branch_protection_configuration` | Once after such an event | S6 |
| H-54 | `c-key` | No delivery lists a comparison's files | Once per pair of commits, kept | S6 |
| H-55 | `c-event` | `repository_ruleset`, `branch_protection_rule`, `branch_protection_configuration` | The kept read of H-53 | S6 |
| H-56 | `a` | `repository` and the repository object of every payload | None | S8 |
| H-57 | `c-key` | No delivery carries a commit's tree | Once per commit, kept | S6 |
| H-58 | `c-key` | No delivery lists a comparison's files | Once per pair of commits, kept | S6 |
| H-59 | `a` | `issue_comment`; the A38 review record is parsed at projection | None | S8 |
| H-60 | `c-key` | No delivery lists a comparison's files | Once per pair of commits, kept | S6 |
| H-61 | `a + c-event` | `pull_request` (state, branches, head), `push` (head of `main`) | GitHub's merge commit once per head and base | S8 |
| H-62 | `a` | `pull_request` closed with `merged` and the merge commit | None; the mirror's change wakes the executor | S8 |
| H-63 | `a` | `pull_request` actions `enqueued` and `dequeued`, and its node ID | None | S8 |
| H-64 | `write` | Its own `pull_request` closed delivery confirms it | The write | - |
| H-65 | `write` | Its own `pull_request` `enqueued` delivery confirms it | The write | - |
| H-66 | `write` | Its own `pull_request` `dequeued` delivery confirms it | The write | - |
| H-71 | `write` | Its own `status` delivery confirms it | The write, behind the switch `hub_pr_live` (#2801) | - |
| H-72 | `none` | Removed by #2801 | None; kept data answers it: `hub.core_pull.node_id` | - |
| H-73 | `write` | Its own `pull_request` `ready_for_review` or `converted_to_draft` delivery confirms it | The write, behind the switches of `prflow.ready_writer` (#2531) and `prflow.full_writer` (#2801) | - |
| H-74 | `none` | Removed by #2801 | None; kept data answers it: `agent_hub.ghmirror.runs` | - |
| H-75 | `write` | Its own `workflow_run` delivery confirms it | The write, behind the switch `hub_pr_live` (#2801) | - |
| H-76 | `write` | Its own `workflow_run` delivery confirms it | The write, behind the switch `hub_pr_live` (#2801) | - |
| H-77 | `write` | Its own `workflow_run` delivery confirms it | The write: `prflow.dispatch` (#2441), `records.outside_light` (#2549) and `prflow.live` (#2801), each behind its switch | - |
| H-78 | `none` | Removed by #2801 | None; kept data answers it: `hub.core_pull` and the mirror's `gh_pull` | - |
| H-79 | `none` | Removed by #2801 | None; kept data answers it: the mirror's `gh_pull` | - |
| H-80 | `none` | Removed by #2801 | None; kept data answers it: the mirror's `gh_pull_event`; `core_branch.linear_since` for the base's pushes | - |
| H-81 | `none` | Removed by #2801 | None; kept data answers it: none; the `403` is recorded as the refusal | - |
| H-82 | `write` | Its own `workflow_run` delivery confirms it | The write, behind the switch `hub_pr_live` (#2801) | - |
| H-83 | `c-token` | No delivery; an OAuth token is issued | Unchanged; not planned: a person's call outside the platform's budgets | - |
| H-84 | `c-token` | No delivery; the identity of a token | Unchanged; not planned: a person's call outside the platform's budgets | - |
| H-85 | `a` | `pull_request` every action | The search; not planned: a person's call outside the platform's budgets | - |
| H-86 | `a` | `issues` | The list; not planned: a person's call outside the platform's budgets | - |
| H-87 | `write` | Its own `issues` `opened` delivery confirms it | The write; not planned: a person's call outside the platform's budgets | - |
| H-88 | `a` | `repository` and the repository object of every payload | The read; not planned: a person's call outside the platform's budgets | - |
| H-89 | `a` | `issues` | The read; not planned: a person's call outside the platform's budgets | - |
| H-90 | `write` | Its own `issues` `assigned` delivery confirms it | The write; not planned: a person's call outside the platform's budgets | - |
| H-91 | `a` | `issue_comment` | The read; not planned: a person's call outside the platform's budgets | - |
| H-92 | `write` | Its own `issue_comment` `created` delivery confirms it | The write; not planned: a person's call outside the platform's budgets | - |
| H-93 | `c-token` | No delivery; the identity proof of the App's key | Unchanged; not planned: a person's command | - |
| H-94 | `c-key` | No delivery; the bot user's ID is fixed per App | The read; not planned: a person's command | - |
| H-95 | `b` | `installation`, `installation_target` | The read; not planned: a person's command | - |
| H-96 | `a` | `pull_request` `opened` (the author) | The read; not planned: a person's command | - |
| H-97 | `b` | `pull_request`, `check_suite`, `status`, `push` to the default branch | The read on its interval until the mirror serves those facts | S6 |
| H-98 | `c-event` | `repository_ruleset`, `branch_protection_rule`, `branch_protection_configuration` | The kept read of H-53 | S6 |
| H-99 | `a` | `pull_request_review` | The kept reviews of H-43 | S8 |
| H-100 | `c-key` | No delivery carries a blob | Once per blob, its rows kept (#2784) | - |
| H-101 | `c-event` | `push` to the base branch that names a path of a series directory | Once after such a push; the names are kept | S6 |
| H-102 | `c-key` | No delivery carries a blob | Once per blob, only its requirements kept | S6 |
| H-103 | `c-event` | `push` to the base branch that names the path | Once after such a push; the parsed result is kept | S6 |
| H-104 | `write` | Its own `check_run` delivery confirms it | The write; it reads no GitHub answer, its runs come from the `workflow_run` deliveries of the mirror (#2915) | - |
| H-105 | `c-key` | No delivery names a commit's parents for a merge the hub did not write | Once per commit | - |
| H-106 | `c-key` | No delivery carries a comparison | Once per head, its result kept (ADR-2930) | - |
| H-107 | `c-key` | No delivery carries a file | Once per head, its result kept (ADR-2930) | - |
| H-108 | `c-key` | No delivery names a file's mode and blob | Once per head, its result kept (ADR-2930) | - |
| H-109 | `c-key` | The hub keeps no base branch of a pull request outside the core repositories | Once per comparison, its result kept (ADR-2930) | - |
| H-110 | `c-key` | The deliveries the hub received name a change of the base branch, but a lost one would be missed, so they prove none | Once per comparison of two own changes, its result kept (ADR-2930, ADR-3099) | - |
| H-111 | `none` | A user's order; its run arrives as `workflow_run` | None; a write confirmed by `workflow_run` | - |
| H-112 | `none` | A user's order; its attempt arrives as `workflow_run` | None; a write confirmed by `workflow_run` | - |
| H-113 | `c-event` | `push` to the two branches and `pull_request` give the heads and the open pull request; no delivery carries a file | Once per run; a gap of E-93 until the hub's own rows answer it | - |
| H-114 | `c-key` | No delivery carries a link, which ends after minutes | Once per VM; a gap of E-93 until the owner decides | - |
| H-115 | `b` | The repository object of every payload | A field of the anchor reconciliation's repository query | S8 |
| H-116 | `b` | `member`, `team`, `membership`, `organization` | The list every 120 seconds and no read at a membership event, as the deliveries name no role in a repository | - |
| H-117 | `none` | The repository is outside the kept ones; a person asks for one pull request | Unchanged: one read per name | - |
| H-118 | `write` | Its own `check_run` delivery confirms it | The write; its runs come from the `workflow_run` deliveries of the mirror (ADR-3794) | - |
| H-119 | `c-key` | No delivery carries a comparison, and a lost one would be missed | Per base, its answer kept until a read breaks the chain of confirmed tips (ADR-695 addendum of 2026-12-30) | - |
| H-120 | `c-key` | No delivery carries a file | Once per base commit; a gap of E-93 until the hub's own rows answer it | - |
| H-121 | `write` | Its own `status` delivery confirms it | The write | - |
| H-122 | `write` | Its own `status` delivery confirms it | The write; the judgement is the stored fact | - |
| H-123 | `write` | Its own `pull_request` delivery confirms it | The write; its comparison runs only when the two heads the deliveries gave differ | - |
| H-124 | `b` | `push` (the ref and `after`) | At the last read of a build, since a lost delivery would leave an old definition | S8 |
| H-125 | `write` | Its own `check_run` delivery confirms it, and names the check run of a creation without an answer | The write | - |
| H-126 | `c-key` | No delivery carries a listing, a comparison or a file, and the mirror keeps no address of a check run | Once per commit, the comparison also per head, the jobs per run, kept; the tips again at the end of such a build | S6 |
| H-127 | `b` | `push` names the files of a commit; no delivery names a merge base or a signature of a base merge | At a build of the facts, never at the merge | S8 |
| H-128 | `write` | Its own `pull_request` delivery (`synchronize`) confirms it | The write | - |
| H-129 | `c-key` | No delivery names a merge base | Once per head and new start, kept | S6 |
| H-130 | `c-key` | `push` names the files of a commit, never their content | With the read of a head without any check, kept per head, branch and base, and with its build | S6 |
| H-131 | `c-key` | No delivery names the state of a workflow | As H-130 | S6 |
| H-132 | `c-key` | No delivery names the Actions setting of a repository | As H-130 | S6 |
| H-133 | `b` | `pull_request` of the named repository, where the App is installed | With the read of the pull request that names it | S6 |

Notes to the verdicts:

20. The reconciliation decides in `_differs` (`pulls/reader.py`) which listed pull is read again.
    It compares the tuple `(updated_at, head_sha, ci, comments)` of the stored row with the listed one, where `ci` is the state of the rollup and `comments` the count of comments.
    It also compares the merge state once GitHub lists an answer, the stored `counted`, the derived class and `merge_ready` its stored facts give, and the Review 2 model of the base.
    `reconcile` itself queues every stored open pull that GitHub no longer lists and writes the repository's facts, the count of open issues and the listed branches.
    The anchor reconciliation must keep every one of these fields.
21. The draft hold is decided by `load_draft_hold` (`automerge/rules/draft_hold.py`), which `guarded` in `automerge/rules/guard.py` feeds with the timeline, newest first.
    It uses only the events `ready_for_review` and `convert_to_draft`, and of each its `id`, its `created_at` and the actor's `type`, `id` and `login`.
    Only an actor of the type `User` counts.
    The `pull_request` deliveries `converted_to_draft` and `ready_for_review` with their sender exist only since the hook, so the import reads the timeline of every open pull request once.
22. H-11 and H-32 return comment texts, which the reader parses for the A38 review records.
    The import parses the review records of every open pull request once; the text itself is not kept (open decision O-7).
23. V1 of [webhook-facts.md](webhook-facts.md) asks whether the deliveries carry the check runs another App created.
    F9 asks whether the sender of a `status` delivery is the status's creator.
    `trusted_states` in `automerge/rules/policy.py` trusts a status by its `creator`, and `approval_state` trusts a check run by its `app.id`.

### Rows that needed judgement

- H-04, H-05: no event reports the App's own identity, and `_fresh` in `dfx_app/provider.py` verifies again before a token once the last check is older than `VERIFY_SECONDS` 600.
  So both are `c-token` and stay unchanged; the job `dfx_app.verify` sends each 12 times an hour, and `_fresh` adds one only when the job's check is stale.
- H-06: the same identity proof as H-05, for the head read installation, so `c-token`; it is sent only while the switch `head_read_installation` is on.
- H-08: the token exists only for H-09, so it is `c-token`, one per hour, with H-09.
- H-11: one query reads four kinds of fact, so the verdict is combined; its comment and context pages are `a`.
- H-12: the stage decision asks whether a commit is behind a branch, so `a + c-key` under the rule for comparisons; the merge commit is `a`.
- H-20: the fact is a check run the approval App created, trusted by its `app.id`; `a (conditional)` until V1 is confirmed (note 23).
- H-21: the fact is a status with its creator; the `status` payload has a `sender` and no `creator`, so `a (conditional)` until F9 is confirmed (note 23).
- H-22: the check runs of GitHub's merge commit arrive as `check_run` deliveries of that commit, so one verdict for both commits.
  Runs that another App created count here, so `a (conditional)` until V1 is confirmed (note 23).
- H-30: the light checks by name may be runs another App created, so `a (conditional)` until V1 is confirmed (note 23).
- H-34: `a`, but the deliveries with their sender exist only since the hook, so one import read of the timeline remains (note 21).
- H-36: `REVIEW.md` is read at the base commit, not at a branch head, so `c-key` and not `c-event`.
- H-38: the caller uses the comparison's file list as well as the relation, so `c-key` alone.
- H-39: a tree is read for its entries, immutable per tree, so `c-key` and not `c-content`.
- H-42: a blob is content, but the hub reads it once per blob and keeps only a verdict, so `c-key`.
- H-47: the repository activity gives the time of the push that set the head, which the `push` delivery carries, so `a`.
- H-49, H-50: the feature files are read at the head commit and at the merge base, both commits, so `c-key`.
- H-52: the allowed merge methods are fields of the repository object of every payload.
  A change of them has no event of its own (`repository` `edited` names only `default_branch`, `description`, `homepage` and `topics`), so `b`.
- H-62, H-63: the executor's looks are a re-read loop; the loop ends and the mirror's change wakes it, so `a`.
- H-31: `none` because no code reaches it; reached, its pull and check reads would be `a` and its gate file of the base branch `c-event`.
- H-40, H-44: the permission is kept at most 300 seconds, today's rebuild interval `REBUILD_S`.
- H-71, H-73, H-75 to H-77 and H-82 are writes; H-72, H-74 and H-78 to H-81 are `none` because #2801 removed them: the kept pull request, the mirror's workflow runs and the pull events answer what they read.
- H-83, H-84: an OAuth exchange and its user lookup, so `c-token` under the rule for token exchanges.
- H-85: the search reads open pulls by author and assignee, which are pull request facts, so `a`.
- H-93: `GET /app` proves that the key belongs to the App before the record is stored, so `c-token` as H-04.
- H-94: the bot user's ID is fixed per App and no delivery reports it, so `c-key`.
- H-95: the installations of an App, so `b` under the rule for installations.
- H-83 to H-96: a person's call or command; each has the verdict of its kind and is not planned, so its package is `-`.
- Package: H-03, H-08 and H-09 are S5, H-10 and H-11 are S7.
  A row of H-12 to H-63 whose verdict is only `c-key` or `c-event` is S6, every other one S8, except H-31 (`none`), which is `-`.
  H-100 reads each blob once already and H-105 to H-110 keep their result, so they are `-`.
  Every other row is `-`.

### Rows that end with the records

Amended on 2026-12-24 (#2403): with the switch `records_decide` of [pull-request-records.md](../pull-request-records.md) on, the rows below end; a row ends only where the code on develop proves it or that concept names its replacement, and every other row stays.
A row that ends gets no new work in any package; its verdict and package above stay as the record of what held.

- H-40: ends; the carry by records reads no poster (`visual_copy.cover_recorded`).
- H-59: ends; replaced by the review record of the older head (`carry.review2_counts`).

### Counts

| Verdict | Rows |
|---|---|
| `a` | 23 |
| `a (conditional)` | 4 |
| `a + b + c-event` | 1 |
| `a + c-event` | 2 |
| `a + c-key` | 1 |
| `b` | 13 |
| `c-event` | 10 |
| `c-key` | 35 |
| `c-content` | 0 |
| `c-token` | 10 |
| `write` | 19 |
| `none` | 11 |
| Total | 129 |
