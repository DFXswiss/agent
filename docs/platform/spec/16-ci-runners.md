# 16 – CI runners: GitHub Actions jobs in throw-away VMs

Rules [E-34](../KONZEPT.md#e-34), [E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36).
Also touched:
[E-32](../KONZEPT.md#e-32) (nothing of agent runs on a user's computer except at most one Claude session; it excludes
work devices as pool devices, §10.2, D-25).
Status: decisions D-1, D-2, D-3, D-4, D-9, D-12 and D-13 taken by the
client on 2026-11-27 (§13); **D-2 and D-4 changed on 2026-11-30: CI runs entirely on agent.dfx.swiss, no GitHub
Actions (§13, plan in §18)**; stage 0 documented ([ci/stage0-inventory.md](../ci/stage0-inventory.md)); the stage 1 of
§17 was built for the replaced GitHub Actions trigger and is re-aligned by §18; the other decisions of §13 stay open.

> Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 ([ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-14): a CI check is not bound to its controller's device.
> Package ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) built it (§18.1a): when the controller's device has no room for the check's VM, the hub places the check on an eligible device of the pull request's workgroup with room, which fetches the head from GitHub itself and runs the check; the result comes back sealed through the hub.
> Behind the switch `ci_check_anywhere`; while it is off, a check still waits on its controller's device.
> §6.6 point 4, §17.3, §18.1 and §18.6 say so in their place.

> Rule [E-105](../KONZEPT.md#e-105): where this document describes an interval or a poll that carries an event the user sees, it describes the built state or an older plan; that place is a defect against the rule, not the intended design.

This document is the complete concept for running the self-hosted GitHub Actions jobs of the DFX organisations
through agent.dfx.swiss, on the same devices as its work VMs ([E-35](../KONZEPT.md#e-35) and
[E-36](../KONZEPT.md#e-36); before E-36 the interpretation [A21](../KONZEPT.md#a-21)).
Beyond these three rules and
the interpretation [A20](../KONZEPT.md#a-20) (one VM per job) it decides nothing: recommendations (such as the
trust classes of §5) are marked as such, and every choice is listed in §13 with its options and the factual tendency
of the research; every number that is not yet known is listed in §14.
Sources are given in square brackets and
resolved in §16; repository paths are relative to `DFXswiss/agent`.
"[OPS]" stands for the operator's infrastructure
documentation (an internal repository; the concrete assignment of devices, labels and repositories is kept there and
not repeated here).

**Rule [E-78](../KONZEPT.md#e-78) (2026-12-11) takes precedence over this document:** a runner device is a plain,
interchangeable VM host.
Where this document places the CI controller, its key, a registry token or a build on a pool
device, it describes what is built today, an open deviation ([KONZEPT part D](../KONZEPT.md#d-offen)), and no
permission: nothing of it is set up on a device anew or extended.

## 1. Purpose and scope

### 1.1 What "all self-hosted runs" means
- Every job of a repository in a DFX organisation whose `runs-on` today names a self-hosted label runs, after the
  migration (§12), on a runner that agent.dfx.swiss starts for exactly one job (by the assumption of §3.2, any
  matching job GitHub assigns to it) in a fresh VM and deletes afterwards ([E-34](../KONZEPT.md#e-34), VM per job:
  [A20](../KONZEPT.md#a-20)).
  The host-bound jobs of §1.3 are not covered by A20; decided (D-1 (c), 2026-11-27):
  they move to a signed pull deployment without an Actions runner ([KONZEPT part D](../KONZEPT.md#d-offen) keeps the
  deviation open until it is built).
- **Which jobs run (D-12):** only jobs that belong to a pull request a session of agent.dfx.swiss created, the push
  after its merge, and the scheduled runs and deploys of a repository under its fixed task (§17.3).
  A pull request a
  person opens directly on GitHub does not run on agent.dfx.swiss - except the release pull request a release rule of
  the repository names (extension of D-12 of 2026-12-06, §18.2: from the repository's own branch, exactly a configured
  head and base branch), which runs under the fixed task without the Review 1 hold, and except the light checks the hub's
  own CI controller runs for a pull request no task leads (extension of D-12 of 2027-01-01, §18.1c).
- Organisations in scope: the DFX organisations on GitHub, each with its own installation of the CI app (§4).
  The
  exact list of organisations, repositories and labels is the inventory of stage 0 (§12) and is kept in [OPS].
- Repositories documented with self-hosted CI in [OPS] include a private product repository and `DFXswiss/realunit-app`
  (where the golden tests of the latter run today is open, §8.5, D-17); their current runners and fork-PR settings are
  part of the stage 0 inventory ([OPS]).
  `DFXswiss/agent` itself uses GitHub-hosted runners only
  (`runs-on` of the workflows in `.github/workflows/`); [ADR-817](../adr/817-ci-never-queues-for-hours.md) builds,
  switched off, the delegation of its pull requests' suites to the platform CI of section 18 (no self-hosted runner).
- GitHub-hosted jobs stay as they are; moving them is not part of E-34.

### 1.2 Job classes

- Class: Linux, portable
  - Examples (by kind): lint, unit and integration tests, PR hygiene checks, guards, Dockerfile lint
  - Runs in: Linux CI VM (§7)
  - Reason: Needs nothing of the host
- Class: Linux, build
  - Examples (by kind): container image builds and publishing
  - Runs in: Linux CI VM, trust class T (§5)
  - Reason: Needs Docker/Buildx and short-lived registry credentials only.
    As decided (ADR-865, ADR-538 section 4c, §18.8): the VM gets no credential and only writes an OCI archive; the central executor checks it and pushes it with the registry token, a central secret only it opens; the CI controller on a pool device builds nothing and keeps no registry token; the VM is of kind `ci` in the shared pool, no layer cache.
    The hub's loop and the executor's steps are built and read the root-signed rules and the records; the archive channel's transport (D-538-6) is not built, so no image is built yet
- Class: macOS
  - Examples (by kind): iOS/macOS app builds, iOS simulator, golden (pixel) tests, script tests that need real macOS tools
  - Runs in: macOS CI VM (§8), at most 2 per device
  - Reason: Needs Xcode or macOS/BSD tools
- Class: Privileged
  - Examples (by kind): infrastructure plans and applies, tunnel token handling
  - Runs in: Linux CI VM, class P, last (§12)
  - Reason: Not host-bound in principle: state and provider credentials need a place and a credential concept first (§12 stage 7; current state: [OPS])
- Class: Host-bound
  - Examples (by kind): deploy jobs in which a device sets itself up, drift checks of a device, reconcile/ensure jobs against one device, key generation and connector installation on a device
  - Runs in: **No VM, no runner** – signed pull deployment: the target device fetches and verifies its update itself (D-1 (c), decided 2026-11-27; deviation open until built, [KONZEPT part D](../KONZEPT.md#d-offen))
  - Reason: See 1.3

### 1.3 Why host-bound jobs cannot run in a VM
- A deploy job of this kind installs operator keys and user-session settings on the device itself [OPS].
  A CI VM has
  no mounts and no forwards (`images/workvm.yaml:20,36-43`); it sees neither the home directory nor the launchd jobs
  of the host.
- A way back from the VM to the host (SSH) would break boundary B4 ("only the host initiates connections",
  [00 §3](00-overview.md#3-trust-boundaries)).
- The operator's model "every device deploys itself" is documented with reasons; an SSH fan-out from a central host
  was rejected [OPS].
- Consequence: these jobs cannot move into a CI VM.
  Today they run on a deploy runner outside the platform, which
  contradicts [E-34](../KONZEPT.md#e-34) and [E-35](../KONZEPT.md#e-35); [A20](../KONZEPT.md#a-20) does not cover
  them.
  **Decided (D-1 (c), 2026-11-27): signed pull deployment.**
  The target device fetches its update itself and
  applies it only after verifying the signature; no Actions runner runs on it, and no class H runner exists.
  Until the
  pull deployment is built the deploy runner outside the platform stays an open deviation
  ([KONZEPT part D](../KONZEPT.md#d-offen)); it is not part of stage 1.

### 1.4 Linux and macOS share
- Most jobs are Linux jobs.
  The macOS share is probably small: most script tests inspected use stubs; only a few need
  real macOS tools (§8.5).
  **Assumption** (research 2): after moving the portable parts to Linux, a small macOS core
  suite remains.
- **To be measured:** the share, by running the whole script-test list once under Ubuntu (M-14, §14).

### 1.5 Known gaps of today's state
- Every label that a workflow requests needs an active host, and GitHub Actions must be enabled in the repository;
  stage 0 (§12) compares both with the current state, which is kept in [OPS].
- `--ephemeral` alone gives a fresh registration, not a fresh environment; a fresh environment per job needs the VM of
  [A20](../KONZEPT.md#a-20).

## 2. Terms

- Term: Job
  - Meaning: One job of a GitHub Actions workflow run; the unit GitHub assigns to one runner.
- Term: JIT runner
  - Meaning: A runner registered with a just-in-time configuration (`generate-jitconfig`, §3); it needs no registration token and takes one job.
- Term: Ephemeral runner
  - Meaning: A runner that de-registers automatically after one job (`--ephemeral`); a JIT runner behaves the same.
- Term: Scale set
  - Meaning: A named set of runners with labels in one runner group, served by a listener over a long poll (`actions/scaleset`, ARC).
- Term: Runner group
  - Meaning: GitHub's access unit for self-hosted runners in an organisation or enterprise: which repositories and workflows may use the runners.
- Term: Trust class
  - Meaning: U, B, T, P or H (§5): what a job may see and reach.
    One class = one runner group = one pool.
- Term: CI profile
  - Meaning: A golden image plus VM size for CI: `ci-linux-arm64` (§7) or the macOS CI image (§8).
    It differs from the session golden and the work image.
- Term: Pool device
  - Meaning: An execution device of the operator (macOS, Apple silicon) in the one shared pool ([E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36)): it runs session VMs, work VMs and CI VMs.
    A role, like "runner device" ([00](00-overview.md)).
    A device a customer adds is not a pool device.
- Term: Workload kind
  - Meaning: What a VM is for: **interactive** (session VMs), **work** (work, test run and browser VMs, `13-work-vm.md`) or **CI** (CI VMs).
    "Agent VMs" are the first two.
- Term: CI controller
  - Meaning: The process on a pool device that listens for jobs, starts VMs, hands over JIT configurations and deletes VMs (§6).
- Term: Markers
  - Meaning: **Assumption**, **Unsure** and **To be measured** carry over the markers `Annahme:`, `Unsicher:` and `Messung nötig:` of the two research reports of 2026-11-25 unchanged in meaning; a marker without a research source is this document's own (e.g. the placement order of §6.6).

## 3. GitHub mechanics

### 3.1 Documented

- Topic: JIT
  - Finding: `POST /orgs/{org}/actions/runners/generate-jitconfig` or `/repos/{owner}/{repo}/…`; required: `name`, `runner_group_id`, 1–100 labels; answer carries `encoded_jit_config`
  - Source: [GH-REST]
- Topic: `--ephemeral`
  - Finding: De-registers after one job; GitHub recommends autoscaling with ephemeral runners
  - Source: [GH-RUNNER-REF]
- Topic: Registration token
  - Finding: Expires after one hour
  - Source: [GH-REST]
- Topic: Job acceptance
  - Finding: A job assigned to a runner that does not take it within 60 s is queued again
  - Source: [GH-RUNNER-REF]
- Topic: Queue
  - Finding: A job waits at most 24 h
  - Source: [GH-LIMITS]
- Topic: Job duration
  - Finding: Up to 5 days
  - Source: [GH-LIMITS]
- Topic: Runners per group
  - Finding: 10 000
  - Source: [GH-LIMITS]
- Topic: Registrations
  - Finding: 1 500 per 5 min per repository/organisation/enterprise
  - Source: [GH-LIMITS]
- Topic: Orphaned runners
  - Finding: Removed after 14 days; ephemeral ones after 1 day without connection
  - Source: [GH-REMOVE]
- Topic: Logs
  - Finding: Runner logs of ephemeral runners must be saved externally
  - Source: [GH-RUNNER-REF]
- Topic: `workflow_job` webhook
  - Finding: `queued`, `waiting`, `in_progress`, `completed`; an app needs Actions: read
  - Source: [GH-WEBHOOK-EVENTS]
- Topic: Failed webhooks
  - Finding: No automatic redelivery
  - Source: [GH-WEBHOOK-FAILED]
- Topic: Webhook autoscaling
  - Finding: Possible, depends on timely delivery; GitHub points to ARC or the scale-set client
  - Source: [GH-RUNNER-REF]
- Topic: REST limit of an app installation
  - Finding: 5 000/h, scaling up to 12 500/h; Enterprise Cloud 15 000/h
  - Source: [GH-RATE]
- Topic: Secondary limits
  - Finding: 100 concurrent requests, 900 points/min; content-creating requests usually 80/min and 500/h
  - Source: [GH-RATE]
- Topic: Job-completed hook
  - Finding: Runs before the job ends; unsuitable for VM teardown
  - Source: [GH-HOOKS-SCRIPTS]

### 3.2 Not documented (found in none of the primary sources read)
- The lifetime of a JIT configuration.
- How long a registered JIT runner without an assigned job may wait; the 60 s apply only from assignment.
- An upper bound per organisation.
- Whether `generate-jitconfig` counts against the 500/h content-creation limit.
- **Assumption:** a JIT runner is not bound to a job ID (the request knows only name, group, labels, work folder), so
  GitHub gives it any matching job.
  Trust classes must therefore be separated by runner groups (and labels within a
  group), never by "the job for which the VM was started".
- **To be measured:** M-1 and M-2 (§14).

### 3.3 Runner versions
- Registration needs at least v2.329.0, jobs need a higher version; full enforcement on GitHub Enterprise Cloud from
  2026-09-29 [GH-VERSION-1].
- Every new release must be installed within 30 days; security updates can pause assignments at once [GH-VERSION-2].
- Contradiction: the runner reference named 63 days at retrieval [GH-RUNNER-REF].
  Planning uses the stricter 30 days.
- **Unsure:** both changelogs say "GitHub Enterprise Cloud"; whether the same holds for Free and Team organisations on
  github.com is not stated explicitly.
- Check endpoint: `GET /orgs/{org}/actions/runners/deprecations/{version}` [GH-REST].
- Listed as latest: v2.338.2 of 26 October (year not shown), with a `linux-arm64` package [GH-RELEASES].
- Consequence (recommendation): pin the runner version in the image instead of auto-updating in each VM (auto-update
  costs start time), watch the deprecation endpoint, rebuild at the latest every two to three weeks (§7.4, §11.5).

### 3.4 Scale sets without Kubernetes
- ARC: the listener holds an HTTPS long poll, receives "Job Available", checks the target count and acknowledges;
  then JIT configuration and ephemeral runner are created; no webhook [GH-ARC].
- `actions/scaleset` [SCALESET]: Go client, **Public Preview** ("API is stable", interfaces and examples may change;
  release section empty at retrieval; Go ≥ 1.25).
  Scope repository, organisation or enterprise; app authentication
  preferred; own JWT provider possible (KMS/HSM).
  Poll held about 50 s, client timeout 2 min; unacknowledged messages
  are redelivered.
  Scaling follows `statistics.TotalAssignedJobs`, not single messages (at most 50 per answer).
  Jobs not
  taken are reassigned up to three times.
  Example outside Kubernetes: `examples/dockerscaleset`.
- GitHub names VMs and macOS as target platforms and several labels per set [GH-CHANGELOG-FEB].
- **Unsure:** no stable specification of the wire protocol was found; a Python reimplementation would couple to
  preview internals.
  Community ports (Rust, TypeScript) are not official.

### 3.5 Trigger options

| Option | Advantage | Drawback |
|---|---|---|
| **A** scale-set client as a Go sidecar | Official, outbound only, no webhook | Preview; second language next to the Python runner |
| **B** webhook + JIT | Public REST API | Inbound endpoint, lost deliveries (no redelivery), reconciliation still needed |
| **C** polling + JIT | Close to the operator's current feeder | API budget, latency, assignment races |
| **D** fixed JIT stock per pool | Simple | Holds RAM; waiting limit of an unassigned JIT runner unknown (§3.2) |

**Decided (D-2 (a), 2026-11-27): option A**, `actions/scaleset` as a Go sidecar of the controller (pinned version,
§17.2); it deviates least from the trust boundaries (outbound only, nothing at the hub).

## 4. Organisations, permissions, plans, cost

### 4.1 One app, one installation per organisation
- A GitHub App with one installation per organisation; per organisation its own installation token, runner groups,
  scale sets and API budget.
  The operator's current feeder already serves two organisations this way [OPS].
- Minimal permission: organisation level **Self-hosted runners: read/write**.
  Repository level would need
  Administration: read/write plus Metadata: read, which reaches much further; a classic PAT would need `admin:org` or
  `repo` [GH-ARC-AUTH], [GH-APP-PERMS].
  Actions: read is added only for webhooks or job metrics.
- The CI app is **separate** from the existing user app of [ADR-015](../adr/015-github-app-device-flow-rest-only.md)
  (Contents, Pull requests, Issues; user-to-server tokens).
  **Decided (D-4, 2026-11-27):** an own GitHub App "agent CI"
  owned by DFX, only with the right to register runners; its key lies only with the controller on the pool devices,
  never in a VM, never at the hub.
  The client then ordered (2026-11-27) that agent.dfx.swiss creates the app itself
  through GitHub's app-manifest flow in the platform browser, with only the organisation permission **Self-hosted
  runners: write** (`organization_self_hosted_runners`; Metadata: read is granted to every app) – §17.9.
  The scale
  sets are therefore registered at the organisation (its default runner group, available on the Free plan), one per
  repository; the repository permission Administration is not requested.
  Tracing a `push` after a merge to its pull
  request (D-12) would additionally need **Actions: read** and **Pull requests: read**; without them such jobs are not
  taken (§17.3, open point of §13).
- **Unsure:** whether one of the operator identities on GitHub is an organisation or a user account [OPS]; a user
  account offers only repository-level runners (**Assumption**).

### 4.2 Runner groups and plan
- Additional organisation runner groups are documented from the Team plan; default access is private repositories
  only; policies restrict repositories and workflows [GH-ACCESS], [GH-GROUPS].
- **Decided (D-9 (b), 2026-11-27): the Free plan stays, with repository runners** – one scale set per repository
  (§17.1).
  With the app's organisation permission (§17.9) each repository's scale set is registered in the
  organisation's default runner group under the repository's label; jobs of other repositories that name it are not
  taken (§17.3).
  Repository runners cannot separate classes within one repository; with D-12 no foreign PR code runs (only
  pull requests a session of the platform created, and since 2026-12-06 the release pull request a release rule names
  from the repository's own branch, §18.2 - never a fork), so one class per repository suffices and the separation
  problem of the Free plan falls away.
- Enterprise: groups can be shared across organisations and the scale-set client supports the scope.
  Whether DFX has
  an enterprise account is not documented; technically it is not needed.

### 4.3 Cost

- Date: December 2025
  - Finding: Announcement of USD 0.002/min for self-hosted from 2026-03-01; later postponed.
    The page names 15 December for the postponement and 16 December for the announcement (inconsistent)
  - Source: [GH-PRICING-2026]
- Date: same
  - Finding: Public repositories were to stay free under that plan
  - Source: [GH-PRICING-2026]
- Date: 2026-11-25
  - Finding: Billing documentation: self-hosted "Free"; no new date.
    Postponed, not visibly cancelled
  - Source: [GH-BILLING]

- Still billable: artifact and package storage USD 0.25/GB-month; cache above 10 GB per repository USD 0.07/GB-month
  [GH-BILLING].
  The billing page mentions different rates for Copilot code review on ARC runners; to be checked.
- Comparison: GitHub-hosted macOS USD 0.062/min [GH-RUNNER-PRICING]; GitHub-hosted runners are forbidden in the main
  infrastructure repository [OPS].
- Platform billing (**decided, D-13, 2026-11-27**): "Die Abrechnung erfolgt dann über ci job --> zugehörender pr -->
  zugehörender task --> Workgroop in dem sich der task befindet".
  CI VM runtime is billed like work VM runtime
  ([ADR-062](../adr/062-prepaid-credit-and-usage-billing.md), [Idee 46](../KONZEPT.md#k-idee-46)) to the workgroup of
  the job's task (§17.6).
- **To be measured:** M-3 (minutes per organisation and month, the cost risk if the fee returns).

## 5. Trust classes

**Note after D-9 and D-12 (2026-11-27):** with repository runners every repository is one scale set and one class,
and only code of pull requests a session of the platform created runs (no fork or foreign PR code; since 2026-12-06
also the release pull request a release rule names from the repository's own branch, §18.2); classes are kept
apart by repository, not by runner groups.
The class model below stays the reference for D-20 and D-26.

**Recommendation, not decided** (research 1 §4.2; class model: decision D-26, separation per class: D-20).
Labels are
chosen by the workflow author and are therefore **no security boundary**.
Every class has its own runner
group (with repository and workflow policies), its own scale set and its own VM pool; classes share no labels and no
writable cache.
"VM pool" means separate warm VMs and slot accounts per class; the devices below them are the one
shared pool of [E-35](../KONZEPT.md#e-35) and [E-36](../KONZEPT.md#e-36) (§6.6).

- Class: **U** untrusted
  - Examples: every job that executes code not yet on a protected branch, public or private: fork PRs, same-repository PR tests, pushes to unprotected branches
  - Runner group: own group, only the repositories that need it
  - Secrets: none – a requirement on the repository, not something runner group, scale set or VM pool can enforce; without the preconditions of §9.6, U jobs from the same repository are **not** secret-free
  - Egress: strictest (decision D-8)
  - Cache: read-only (image pre-warm, read-only proxy); never writes a shared cache
  - Pool: own; recommended only on a pool device that has passed gate U (§9.3; open, D-7, D-20); never a slot account of another class or workload kind; whether U may run at the same time as T/P on one device: D-24
- Class: **B** bot-trusted
  - Examples: the A38 guard, PR base hygiene checks
  - Runner group: own group, base-branch workflows only
  - Secrets: only the token the guard needs
  - Egress: runner minimum set, PyPI and setup-python downloads (or both pre-warmed in the image)
  - Cache: none
  - Pool: own
- Class: **T** trusted build
  - Examples: image builds on protected branches; tests on pushes to and scheduled runs of a protected branch
  - Runner group: own group, protected triggers only
  - Secrets: builds: short-lived registry credentials, environment protection where the plan offers it; tests: none.
    As built for the images of DEV and STG (ADR-865, §18.8): none in the VM - the controller pushes the archive with the token it keeps
  - Egress: registries, package mirrors
  - Cache: writable layer cache per class and repository; as built (ADR-865): no cache, every build starts empty
  - Pool: own; as built (ADR-865): a fresh VM of kind `ci` in the shared pool (§6.6), no own group, scale set or pool
- Class: **P** privileged
  - Examples: infrastructure plans and applies from protected branches, tunnel tokens
  - Runner group: own group, protected workflow refs only; migrated last (§12 stage 7)
  - Secrets: provider credentials after a credential concept (§12 stage 7)
  - Egress: runner minimum set plus provider APIs only
  - Cache: none
  - Pool: own
- Class: **H** host
  - Examples: deploy, drift, reconcile on a device
  - Runner group: required: own group, only the one repository and its protected workflow refs, no PR trigger
  - Secrets: only what the device's own jobs need
  - Egress: only what the device's own jobs need
  - Cache: –
  - Pool: **no VM** (§1.3)

- Egress is in addition to the runner minimum set of §9.4; all egress values are subject to D-8.
  Class B: the guard
  installs Python with `actions/setup-python` and PyYAML with pip (`.github/actions/a38-guard/action.yml:51,64`).
- Class P: recommendation: until stage 7 these jobs run manually (the way back of stage 7), never on the host of a
  pool device; current state: [OPS].
- Class H on a pool device: the deploy runner is persistent and runs on the host, and neither a label nor a changed
  `runs-on` in a PR may reach it; hence the own group.
  If D-9 gives no groups, the recommendation for pool devices is
  the signed pull deployment (D-1 (c)) instead of a deploy runner.
  Both stay open (D-1, D-9).
- U jobs of private repositories are treated as hostile by default, like those of public ones; no class relies on
  fork-PR approval.
  Where a repository has no protected branch, every job that executes its code is class U.
- GitHub warns that environment reviews do not replace missing isolation [GH-SECURE].

## 6. Architecture

### 6.1 Components

- Component: CI controller `agent-ci` with the listener sidecar
  - Runs on: Pool device, own service with its own macOS account next to `agent-runner` (**decided**, D-3 (b))
  - Task: One scale-set session per repository (D-9); long poll to GitHub, outbound only; attributes each job (§17.3); asks the runner for a VM per accepted job; requests the JIT configuration (§17.5)
- Component: Key signer
  - Runs on: Inside the controller's account (**decided**, D-4)
  - Task: Holds the key of the app "DFX Agent" (§17.9); signs app JWTs; the key never enters a VM or the hub
- Component: VM manager
  - Runs on: Pool device (runner area of `agent-runner`, reusing the work VM machinery)
  - Task: Pool, APFS clone, slot account, pf anchor, start, handover, teardown, sweep (`13-work-vm.md` §6, §7)
- Component: Admission
  - Runs on: Pool device, one per device for all workload kinds
  - Task: CPU, RAM, disk and macOS VM budget of the device (§6.6); no VM of any kind starts without it
- Component: CI VM
  - Runs on: Pool device
  - Task: Linux (`ci-linux-arm64`) or macOS CI image; GitHub `run.sh` with the JIT configuration; one job
- Component: Hub
  - Runs on: hub device
  - Task: Optional: device status and content-free metrics only (§6.3)
- Component: Monitoring
  - Runs on: Pool device textfile collector
  - Task: Metrics of §11.2

### 6.2 Data flow and VM lifecycle

```
 GitHub (api.github.com, *.actions.githubusercontent.com)
    ▲  long poll / acknowledge / JIT request (HTTPS, outbound only)          ▲ job traffic of the runner
    │                                                                        │ (HTTPS, outbound, via egress path)
 ┌──┴──────────────────────────── pool device (macOS) ─────────────────────┐ │
 │ CI controller ──JWT──► key signer (CI app key)                          │ │
 │      │ 1 job assigned (class X)                                        │ │
 │      ▼                                                                 │ │
 │ admission: capacity was reserved before the job was taken (§6.6)        │ │
 │ VM manager: 2 take pool VM / APFS clone of the CI image                 │ │
 │             3 start in slot account, pf anchor fail-closed              │ │
 │             4 wait for boot, SSH over vsock                             │ │
 │             5 JIT config on stdin → run.sh (never argv, never cloud-init)│ │
 │      ┌──────────────────────────────┐                                   │ │
 │      │ CI VM: run.sh → one job ─────┼───────────────────────────────────┼─┘
 │      └──────────────────────────────┘                                   │
 │             6 run.sh exits (or wall-clock limit) → read _diag (bounded) │
 │             7 delete VM + disk + aux storage; remove GitHub runner      │
 │             8 sweep every minute: leftover VMs, rows `deleting`         │
 │ textfile metrics ──► monitoring      status (no content) ──► hub (opt.) │
 └─────────────────────────────────────────────────────────────────────────┘
```

- Pool: at most **one** warm, unassigned clone of a current CI image per device in total, not one per class, like
  the work VM pool (`13-work-vm.md` §7); it is taken for the class it was cloned for and refilled for the class the
  controller expects next.
  Its RAM counts in the device admission (§6.6) and it gives way first.
  A VM never serves
  two jobs.
- Handover: the JIT configuration goes after boot over vsock SSH on stdin, never in argv or cloud-init; the work
  image already forbids Lima parameters (`13-work-vm.md` §4, `images/workvm.yaml:3-5`).
  The client README demands:
  "Treat JIT configs as secrets until consumed" [SCALESET].
- Teardown: after `run.sh` ends, plus a wall-clock limit; the job-completed hook is unsuitable because it runs before
  the job ends [GH-HOOKS-SCRIPTS].
  Deletion in a `finally` shielded from cancellation, as for test runs
  (`13-work-vm.md` §12.2); a failed deletion stays `deleting` and is retried by the sweep every minute
  (`13-work-vm.md` §7).
  CI VMs use their own name prefix, and the sweep also removes the GitHub runner registration.
- Reusable: APFS clone, warm pool, FIFO, deletion in `finally` (`13-work-vm.md` §7, §12.2).
  Slot accounts and pf
  (`13-work-vm.md` §6) are reusable only with the changes of §9.3 (accounts and their pf/wrapper/sudoers entries per
  job instead of a fixed installed set).
  Not reusable as is: the `runner.workvm` row requires `task_id`, `org_id` and `wg_id` (and `session_id` for the
  scope `session`) (`13-work-vm.md` §8); the session golden forbids Bash and git (`05-runner.md` §4); output through `workvm-job` is
  not needed for jobs (GitHub carries the logs) but useful for diagnosis.

### 6.3 Role of the hub
- **Superseded by [E-78](../KONZEPT.md#e-78)** (2026-12-11): the CI loop leaves the devices.
  As built:
- Decided with D-3 (b): the CI loop runs without the hub.
  The hub sees what billing and audit need and nothing more:
  the runtime of a CI VM booked to a session of the job's task (`runtime`, `vm_kind` `ci`) and the audit rows `ci.job`
  (IDs and closed codes, §17.6) – no repository, branch or workflow names, no job payloads, no JIT configuration, no
  app key.
  This keeps [§5](../KONZEPT.md#k-5) and the rule that outside services are reached only from the execution
  device ([00 §1](00-overview.md#1-architecture-in-one-picture)).
- The alternative "controller at the hub" (D-3 (d)) is not chosen.
- If the hub is down, sessions keep running and operations wait ([ADR-002](../adr/002-hub-as-coordinator.md)); the CI
  loop must not depend on it (§11.3).

### 6.4 How a CI job fits the KONZEPT model (decided, D-12)
The concern was that a CI job is no user request and belongs to no workgroup ([Grundprinzip](../KONZEPT.md#k-gp),
[§2 Punkt 5](../KONZEPT.md#k-2-b5), [§16 Punkt 2](../KONZEPT.md#k-16-b2)); a VM per job ([A20](../KONZEPT.md#a-20))
differs from a VM per workgroup ([§3 Punkt 5](../KONZEPT.md#k-3-b5)).
**Decided (D-12, 2026-11-27)**, verbatim: „am
beste ist es, wenn der ci job nur läuft, wenn der pr auch über agent gestartet worden ist, und dann ist die kette klar.
es gibt einen task, der task ist auf einen pr verknüpft, die ci läufe hängen dann an diesem pr“.
Confirmed with it:

- A push to develop/main after the merge belongs to the merged pull request and so to its task.
- Scheduled runs and deploys run under a fixed task per repository (e.g. "CI <repository>") in the repository's
  workgroup.
- A pull request a person opens directly on GitHub does not run on agent.dfx.swiss.
  **Extended 2026-12-06** (§18.2):
  the release pull request a release rule of the repository names (the repository's own branch, exactly a configured
  head and base branch, never a fork) runs whoever opened it, under the repository's fixed task, without the Review 1
  hold.
  **Extended 2027-01-01** (§18.1c): the hub's own CI controller also runs the light checks of a pull request no task leads, from a branch of the repository itself, without the Review 1 hold.

So every job has a task, a workgroup and an organization: it is a workload of that task, like a test run
([A9](../KONZEPT.md#a-9)), not an infrastructure workload and not a technical workgroup.
Job audit
([§6 Punkt 4](../KONZEPT.md#k-6-b4), [§11](../KONZEPT.md#k-11)): every taken, refused and ended job leaves an audit
row `ci.job` with time, device, task, workgroup, target (an opaque ID, §18.1) and result; a job that is not taken is a
blocked attempt ([§10 Punkt 8](../KONZEPT.md#k-10-b8)) and is written under the repository's fixed task (§17.6).
It has
no session of its own; the session that bears its runtime is the one that created the pull request.
[E-09](../KONZEPT.md#e-09) (no monitoring inside the work VM) holds for CI VMs as for work VMs: no activity is watched
inside them.
A CI VM is a work VM (`runner.workvm`, scope `ci`), so the same resource figures are read from its kernel:
while it runs, every sampling round its memory (ADR-059 addendum 7, 08-monitoring.md §1.1) and its CPU health
(CPU-HEALTH, 08-monitoring.md §1), and for the check's job the timeline the platform's job helper records (the memory
and CPU time of its cgroup, the VM's MemAvailable and memory pressure; JOB-TIMELINE, 08-monitoring.md §4.1, ADR-059
addendum 8).
The CI-guest clarification of §7.3 remains with D-12: a CI VM runs no Claude Code, so the session rules on git and
shell do not apply to it.

### 6.5 Trust boundaries

- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): B1 browser ↔ hub, B7 agent tool ↔ hub
  - Effect of CI: None
- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): B2 runner ↔ hub, B3 hub ↔ internet
  - Effect of CI: The hub sees neither app key, nor JIT configuration, nor job payload (default of §6.3)
- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): B4 runner host ↔ VM
  - Effect of CI: Holds: the host starts every connection; the VM holds no device key.
    New: the VM receives a JIT configuration, `GITHUB_TOKEN` and workflow secrets of its class – a new data class (§9.6)
- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): B5 guest agent ↔ session
  - Effect of CI: Not present in a CI VM (no guest agent, no session)
- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): B6 execution device ↔ outside services
  - Effect of CI: Holds with option A: GitHub is reached from the device
- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): **New: GitHub / workflow author ↔ CI VM**
  - Effect of CI: Workflow code is untrusted input from the author of the commit or PR.
    The platform's prompt and signature checks do not cover it; isolation (§9.3), classes (§5) and egress (§9.4) are the boundary
- Boundary ([00 §3](00-overview.md#3-trust-boundaries), [PLATFORM-DESIGN §3](../PLATFORM-DESIGN.md#3-trust-boundaries)): **New: CI VM ↔ agent VM on one pool device**
  - Effect of CI: Both kinds run on one host ([E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36): also CI jobs with foreign PR code); the host is the only thing between foreign workflow code and workgroup plaintext – a risk the client carries knowingly by E-36.
    The recommended gate U (open, D-7, D-20) and the separation rules of §9.3

### 6.6 Shared capacity
There is one pool ([E-35](../KONZEPT.md#e-35) and [E-36](../KONZEPT.md#e-36)): every pool device offers its capacity
to agent VMs and CI VMs, and none is kept for CI; CI jobs, also with foreign PR code, run on the same devices as the
work VMs, and an own CI device, even inside the platform, is excluded by E-36.
Parameter names below are
placeholders where the runner does not have them yet; a value is named only where the specification already sets one.
Every other value is **to be measured** and then set (D-10, D-22).

**One admission per device.**
Exactly one admission decides on a device for every kind of VM: workgroup VMs with
their sessions, work, browser and test VMs, and later CI VMs ([05 §3.8](05-runner.md#38-device-admission),
`agent_runner/admission.py`).
It counts free RAM after the host reserve, the CPU load and the disk in one
transaction.
CI plugs into this admission as one more kind; there is no second mechanism.
No kind has a fixed number
or a fixed share, CI included: what is physically free decides ([ADR-075](../adr/075-resource-choice.md) addendum 2).
The client (2026-11-26): "wenn es nur ci runnerbedarf gibt, dann darf es auch 100% sein, ich glaube wir haben das
beste ergebnis wenn wir denen den vorrang geben die noch nicht viele plätze haben".

- Resource: RAM
  - Budget of a device: Physical RAM − the host's base need (4 GiB measured, or `MEMORY_RESERVE_MIB`; 05 §1.3.1)
  - Counted per VM: Configured memory plus the VM's host share (its Lima helper, about 0.2 GiB), from `starting` until the VM is stopped or deleted; warm pool entries count
- Resource: CPU
  - Budget of a device: Enough cores really idle (Release 44, 05-runner.md §3.8): the host's reserve of about 1–2 cores for macOS, the runner and the VMs' I/O (or what `CPU_LOAD_MAX_PERCENT` leaves) and 1 core for a session's start, above the 1 core the CI VM's boot takes
  - Counted per VM: Configured vCPUs
- Resource: Disk
  - Budget of a device: the measured free disk the hub allocates once with its reservations (no volume quota since #1855) − reserve for image generations
  - Counted per VM: Allocated disk or profile size, plus the pool entry reserve (`13-work-vm.md` §7)
- Resource: macOS VMs
  - Budget of a device: 2 (§8.4)
  - Counted per VM: 1 per macOS VM of any purpose; Linux VMs of any kind 0 [APPLE-FORUM]
- Resource: Slot accounts
  - Budget of a device: Accounts installed per workload kind and class
  - Counted per VM: 1 per VM that uses one

- Today's RAM slots are no CPU budget: their vCPUs together may exceed the cores of the device (budgets per device:
  [OPS]).
  A CI VM with a constant full load changes the assumption behind that.
  The ratio of agent VMs next to CI load is
  **to be measured** (M-19, M-20).
- All checks and the reservation are one transaction, so that two requests never take the same capacity.

**No fixed shares.**
`MIN_SHARE`, `MAX_SHARE`, `HEADROOM_INTERACTIVE`, `CI_ORG_SHARE` and `CI_CLASS_SHARE` do not
exist.
With only CI demand, CI may use a device up to 100 %; so may every other kind alone.
A CI VM is not
interrupted, so capacity it holds returns only at a job's end; that time is bounded by the wall-clock limit of the job
(§6.2).
A macOS VM reduces the Linux capacity of its device by its vCPUs, RAM and disk like any other VM.

**Who goes first: the kind with the fewest active instances.**
When room becomes free or several requests come at the
same time, the waiting request of the kind with the fewest active instances **on this device** goes first; on a tie
the older request.
Kinds: sessions (workgroup VMs), work, browser and test VMs, later CI VMs.
Example of the client:
80 % of a device run CI, then a new Claude session and a new CI runner arrive - the session goes first.
A new request
may start only with the room that the waiting requests ahead of it leave (05 §3.8, reason `turn`); with room for all,
all start.
1. A running session, work VM job, test run or CI job is **never stopped silently** to make room.
   The existing stops
   (idle stop, credit, boundary failure, closed task) keep their reasons and stay visible.
   Only what is physically free
   is admitted: RAM after the host reserve, CPU, disk, at most 2 macOS VMs per Mac.
2. A session refused for lack of capacity keeps its place (its age) while the hub places its next attempt, at most a
   short hold; if it fits on another device, the hub may place it there.
3. What may give way, in this order: the warm pool entry of CI, other warm pool entries, idle agent VMs under the
   existing idle rule ([05 §3.7](05-runner.md#37-work-vm-slots-adr-059-addendum-4)): stopped, disk kept, started
   again on demand.
   Whether CI demand may trigger the last step: D-22.
4. A request that does not fit **waits; the budget is not exceeded**.
   A CI check that does not fit on its controller's device goes to an eligible device of its workgroup with room (ML-20, §18.1a); it waits only while no such device has room (or while the switch `ci_check_anywhere` is off).
   CI jobs wait at GitHub (at most 24 h, §3.1): the controller takes a job only for capacity it has reserved, because an untaken job is queued again after 60 s (§3.1).
   How the scale-set client limits the offered capacity is **to be measured** (M-8).
   Work VMs keep their queue (`13-work-vm.md` §7); sessions keep `capacity_exhausted` and the new placement by the hub, with the clear message of [E-02](../KONZEPT.md#e-02).
5. Freed capacity goes to the waiting request of the kind with the fewest active instances, then the older one;
   within a kind its own queue keeps the arrival order.

**Fairness.**
- Between the GitHub organisations and between classes the same rule holds: the waiting job of the organisation or
  class with the fewest active CI VMs on the device goes first, on a tie the older; the oldest waiting age is the
  alarm (§11.2).
  GitHub's own assignment order inside a scale set is not controlled by the platform (§3.2).
- Between organizations of the platform: CI of the operator cannot crowd out the capacity customers pay for, because
  a kind with many active instances always goes after one with few.
- One wide workflow (matrix) counts as many jobs and as many active instances.

**Pool.**
At most one warm VM per device in total (§6.2), not one per kind or class.
A device keeps it only while the hub's switch `warm_vm_pool` is on ([ADR-1824](../adr/1824-vms-only-on-demand-the-warm-reserve-behind-a-switch.md)); otherwise every VM is created on demand.

**Visible.**
`agent-runner status` (`runner.status.admission kind= active= waiting=`) and the metrics
`agent_runner_admission_active{kind}` and `agent_runner_admission_waiting{kind}` show the active instances per kind
and the queue.

**Placement.**
Deterministic, like [Idee 38](../KONZEPT.md#k-idee-38):
1. Filter: device online and not draining; image of the profile present; class allowed (for class U as decided in D-7/D-20, §9.3);
   D-24 respected; macOS profile only with a macOS counter below 2 and a fitting host version (§10.2).
2. Filter: CPU **and** RAM **and** disk of the profile fit, after the room the waiting requests ahead of it need
   (fewest active first).
3. Order: for Linux jobs, devices without use for a macOS profile first, so that macOS-capable capacity stays free;
   then the most free capacity of the scarcest resource; then the smallest device ID.
   **Assumption:** this order is
   good enough; packing large profiles (fragmentation) is **to be measured** (M-20).
4. Reserve, then start.
   If the device loses the reservation before the job is taken, the job returns to the queue.

The CI loop must work without the hub (§6.3), while agent VMs are placed by the hub from the capacity report.
Both see
the same device admission, which has the last word; where the choice between devices is made for CI is D-23.
The
capacity report must therefore show CI use, so that the hub does not offer capacity that CI holds
(`05-runner.md` §3.4, areas report through `USAGE`).

**Effect on interactive sessions.**
CI load may slow sessions through CPU, memory bandwidth, disk, and the shared
egress path.
Criteria, each measured without and with full CI share (M-19): assignment and cold start of a session VM
(target [§3 Punkt 6](../KONZEPT.md#k-3-b6)), time from prompt to first output without the model's share, hook and tool
call latency, `workvm_exec` start latency, CPU wait in session VMs, disk and egress throughput.
The permitted deviation
is a parameter (`LATENCY_BUDGET`, D-22); the 20 % invariant of §11.1 concerns job runtimes and is not carried over
unchecked.
If the budget is exceeded in operation, admission stops **new** CI VMs on the device; running jobs finish.

## 7. Linux CI profile

### 7.1 Image `ci-linux-arm64`
- Base: the pinned Ubuntu 24.04 arm64 cloud image of the work image (`images/workvm.yaml:12-15`), `vmType: vz`.
- Contents (recommendation): GitHub runner, version pinned, `linux-arm64` package [GH-RELEASES]; Docker engine and
  Compose (as in `images/workvm/provision.sh:65-68`) plus Buildx (not in today's package list, `13-work-vm.md` §4);
  a pre-warmed toolcache for the languages in use; git; sshd on vsock.
- Not included: Claude Code, the guest agent, `workvm-browse`, Playwright (unless a class needs it), any credential.
- Template settings as the work image: `mounts: []`, no port forwards, `ssh.overVsock: true`, no SSH agent, no
  `param`, host resolver off (`images/workvm.yaml`, `13-work-vm.md` §6.5).
- amd64: vz cannot run Intel guests on ARM [LIMA-VZ]; Rosetta is configurable [LIMA-TPL-2.3].
  The need for amd64
  images is unknown (inventory, stage 0).

### 7.2 Sizes

> Rules [E-78](../KONZEPT.md#e-78) and [E-79](../KONZEPT.md#e-79) (2026-12-11) take precedence: a CI run orders CPU cores
> and RAM, up to what fits on an M6 Mac mini with 32 GB.
> What follows
> is what is built, an open deviation ([KONZEPT part D](../KONZEPT.md#d-offen)), and no permission.

A VM size is the number of CPU cores N, sold in packages of one core with its RAM and disk (owner rule of 2026-12-14,
[ADR-1085](../adr/1085-vm-sizes-are-cpu-packages.md)).
The sizes, the RAM and disk of each and the old size names have one source, the package catalogue
`contracts/vm/packages.json`; the runner reads it through `src/agent_runner/vm_size.py`, and neither the CI code nor
this section repeats its numbers.
The same sizes hold for every VM of the platform: session, work, test, browser, subagent and warm-pool VMs and the CI
runs for GitHub.
Every check of `.agent/ci.json` names its `cpus` (section 18.1), a size of the table of the class of the device that
runs it (class M6: 1, 2, 4, 8, 12; class M5: 1, 2, 4, 8, 16).
During the transition (ADR-1085 D10) a check may still name a former size `size` instead: the runner reads it by the
`legacy_names` of its device's class (`standard` 4, `large` 8, `xlarge` 12 on M6 and 16 on M5), and the controller logs
the deprecation notice `ci.definition_deprecated` for it; otherwise the former names are read as cores only in history
and in a device's own configuration (section 18.7).
A request without `cpus`, with a size the device's class does not have, with a RAM or disk that does not follow from
the cores, or with a size name next to `cpus` is refused with the code `vm_size_invalid`.
Its message is the fixed sentence of `vm_size`, which lists the sizes of the class sold, followed by the short reason
(`cores missing`, `cores not offered: <v>`, `RAM <v> does not follow from the cores`, `disk <v> does not follow from
the cores`, `size names are gone: <name>`).

The checks of this repository name their cores (`platform` 8, `legacy` 8, `static` 4, `web` 8; pull request #1173).
Each is a size that every class offers (8 is the largest size both classes offer), so every check fits every device
class and runs on any runner device ([E-78](../KONZEPT.md#e-78)).

- The heaviest documented test run, the full test of a private product repository, needs about 6 GiB per Jest
  worker - measured [OPS] (`docs/operations/journal/2026-09-08-dfxci-five-test-w2.md`): `npm test` with
  `--maxWorkers=2` 12.7 GiB in 458 s, `test:gate:cov` with `--maxWorkers=4` 27.0 GiB in 348 s; the operator's budget
  plans about 44 GiB for 8 workers (`infrastructure/dfx02/README.md`).
  At 2 GiB per core a Jest worker needs about three cores: 2 workers fit from 7 cores (14 GiB), 3 workers from 10
  cores (20 GiB), and the largest size (12 cores, 24 GiB) holds at most 3 workers.
  4 workers (27.0 GiB) no longer fit one VM: Jest sharding spreads them over several VMs; 8 workers in one VM are out
  of reach (D-11).
  A test command that sets `--maxWorkers` from the cores of its VM sets it to at most a third of them.
  Keeping the current host is excluded by [E-35](../KONZEPT.md#e-35).
- The current large script-test job uses 16 workers and has its host to itself [OPS]; a VM of at most 12 cores does not
  reproduce that 1:1.
  **To be measured:** M-5.

### 7.3 Differences to the work VM and the session golden

- Topic: Purpose
  - Session golden: Claude Code sessions
  - Work VM / test run VM: session commands, test runs ([E-08](../KONZEPT.md#e-08), [A9](../KONZEPT.md#a-9))
  - CI VM: one GitHub job
- Topic: Shell and git
  - Session golden: forbidden: no Bash, Landlock exec allow-list, no git (`05-runner.md` §4)
  - Work VM / test run VM: free as root
  - CI VM: free (workflow steps are shell and git by nature)
- Topic: Guest agent, Claude
  - Session golden: yes
  - Work VM / test run VM: no guest agent
  - CI VM: no
- Topic: Credentials
  - Session golden: model credential in the memory of the guest gateway (`05-runner.md` §10.2) and a control token handed over at boot (`05-runner.md` §3.2); none in the session sandbox
  - Work VM / test run VM: platform puts none in ([ADR-059](../adr/059-work-vm-on-request.md))
  - CI VM: JIT configuration, `GITHUB_TOKEN`, class secrets (§9.6)
- Topic: Lifetime
  - Session golden: per workgroup
  - Work VM / test run VM: per task/session or per run
  - CI VM: per job

Reason for no Landlock ban in the CI guest: [§9 Punkt 5](../KONZEPT.md#k-9-b5), [§10 Punkt 3](../KONZEPT.md#k-10-b3)
and [§10 Punkt 6](../KONZEPT.md#k-10-b6) bind Claude Code sessions; a CI job runs no Claude Code and is workflow code
by definition.
[E-08](../KONZEPT.md#e-08) exempts only the work VM of sessions, so the CI guest needs its own
clarification in KONZEPT (decision D-12).

### 7.4 Build, pinning, provenance
- Build like the work image (create, provision, smoke, stop, rename with date and hash; `13-work-vm.md` §4).
  Smoke for
  CI: runner `--version`, `docker run hello-world` (online), toolcache present.
- Pinned today: Ubuntu image by digest (`images/workvm.yaml:13-15`), Node and Claude tarballs by SHA (`05-runner.md`
  §3.1).
  Gap: apt packages without versions (`13-work-vm.md` §4); no signature or reproducibility documented for the
  work image.
- Options for trust in the golden image: digest + SBOM; additionally signed; reproducible build – decision D-15.
- Rebuild at least every two to three weeks because of the 30-day version rule (§3.3), on every runner security
  release at once, with the previous generation kept as fallback (recommendation).

### 7.5 Start time
- Measured for the slim session golden (Lima 2.3.0, vz, 4 vCPU/8 GiB): pool assignment 0.10 s, clone + start
  4.3–6.0 s, cold start 8.1–11.5 s, `limactl clone` 0.04 s ([ADR-009](../adr/009-vm-start-under-ten-seconds.md)).
  Not valid for the CI image and the runner registration.
  **To be measured:** M-4.
- vz snapshots are not implemented in Lima v2.3.0 [LIMA-VZ-DRIVER]; about 1 GB host RAM per idle VM, returned only at
  stop ([ADR-009](../adr/009-vm-start-under-ten-seconds.md)).

## 8. macOS CI profile

### 8.1 Licence (note, **no legal advice**; review on the original text required)
Source: macOS 27 software licence agreement (EA2005, 07/11/2026) [APPLE-SLA], read through a text extraction;
section 2B(iii) is also quoted in [APPLE-FORUM].

- Passage: 2B(iii)
  - Wording (excerpt): "to install, use and run up to two (2) additional copies or instances of the Apple Software … within virtual operating system environments on each Apple-branded computer you own or control that is already running the Apple Software"
  - Meaning: Two VMs in addition to the host, per Mac owned or controlled
- Passage: 2B(iii)
  - Wording (excerpt): "(a) software development; (b) testing during software development; (c) using macOS Server; or (d) personal, non-commercial use"
  - Meaning: Closed list of purposes
- Passage: 2B(iii), start
  - Wording (excerpt): "except as otherwise provided in writing, signed, or issued by an authorized representative of Apple"
  - Meaning: More only in writing; Apple DTS named no application route in the forum
- Passage: after 2B(iii)
  - Wording (excerpt): "does not permit you to use the virtualized copies … in connection with service bureau, time-sharing, terminal sharing, relay service or other similar types of services" (except section 3)
  - Meaning: Services for third parties excluded
- Passage: 2B(ii)
  - Wording (excerpt): "If you are a commercial enterprise or educational institution … one (1) copy"
  - Meaning: Own rule for enterprises
- Passage: 3A
  - Wording (excerpt): "Permitted Developer Services means continuous integration services, including but not limited to software development …"
  - Meaning: CI is the leasing purpose of section 3
- Passage: 3
  - Wording (excerpt): "each lease period must be for a minimum period of twenty-four (24) consecutive hours"
  - Meaning: 24 h minimum lease, sole use by the lessee, prior notice to Apple
- Passage: 3D
  - Wording (excerpt): "either a Lessor or a Lessee (but not both)"
  - Meaning: Only one side may virtualise

- Section 3 does not fit: per-minute jobs against a 24 h minimum lease with sole use.
- Enforcement: according to Apple DTS the framework limits macOS VMs (`VZMacPlatformConfiguration`) to two; Linux VMs
  have no fixed limit [APPLE-FORUM].
  The error at the third VM is documented in [ECLECTIC-2022].
- Xcode licence: §2.2A allows "a reasonable number of copies … on Apple-branded computers that are owned or
  controlled by You", internal use only; §2.7 forbids among others hosting and renting [XCODE-SLA].
  VMs are not
  mentioned: **Unsure** whether Xcode in a guest is covered.
  Images with Xcode are never distributed publicly.

- Case: DFX repositories on DFX-owned Macs, development and test
  - Assessment (not legal advice): Plausibly covered by 2B(iii)(a)/(b)
- Case: Production deployments, continuous services in macOS VMs
  - Assessment (not legal advice): Not covered by the purposes; excluded
- Case: RealUnit, 21gifts
  - Assessment (not legal advice): **Open:** group relationship, payment and "own or control" decide whether this is own use or a service to third parties (D-16)
- Case: Fork PRs of external contributors to DFX repositories
  - Assessment (not legal advice): **Assumption:** DFX tests its own software, so close to the licence; clearly more critical as a security question (§9.2)
- Case: Customers of agent.dfx.swiss on DFX Macs
  - Assessment (not legal advice): High risk "service bureau"; section 3 does not fit per-minute jobs → **excluded until the legal review** (D-16, D-21)
- Case: A customer on its own Mac
  - Assessment (not legal advice): The customer would be the licensee; to be reviewed separately

Open legal questions (D-21): does 2B(iii) also apply to preinstalled macOS or to macOS installed by DFU/IPSW
(section 2A separates the cases with "unless you obtained the Apple Software from the Mac App Store, through an
automatic download"; the installation type of each device: [OPS])?
The licence chooses Californian law
according to research 2; no Swiss clause was found – how this relates to DFX's own requirements is to be reviewed.
Is internal charging between group companies already a service?

### 8.2 Tools

- Tool: **Lima**
  - Licence: Apache-2.0 [LIMA-LICENSE]
  - Cost 2 Macs: 0
  - Cost 10 Macs: 0
  - Notes: macOS guests experimental since v2.1, ARM only, `vz` the only VM type, guest not newer than host [LIMA-MACOS]; already used by DFX for installation probes (`docs/platform/manual-checks/own-device.md` §1)
- Tool: **Tart ≥ 2.33.0**
  - Licence: FSL-1.1-ALv2 © OpenAI since 2.33.0 (2026-07-17), each version Apache-2.0 after two years [TART-LICENSE], [TART-RELEASES]
  - Cost 2 Macs: 0 (**Assumption**)
  - Cost 10 Macs: 0 (**Assumption**)
  - Notes: "A Permitted Purpose is any purpose other than a Competing Use"; internal use allowed; "Competing Use" = commercial offer that "offers the same or substantially similar functionality as the Software" – relevant if the platform offered Tart VMs to customers (it sells usage by credit, [ADR-062](../adr/062-prepaid-credit-and-usage-billing.md))
- Tool: **Anka Build**
  - Licence: annual subscription per Apple-silicon host [ANKA]
  - Cost 2 Macs: 2 host licences, price on request
  - Cost 10 Macs: 10, on request
  - Notes: Anka Develop is free but limited to laptops and one VM, unsuitable for CI servers
- Tool: **Orka / Orka Engine**
  - Licence: key required, price through sales [ORKA-PRICING]
  - Cost 2 Macs: on request
  - Cost 10 Macs: on request
  - Notes: Engine on-prem from macOS 15, headless VMs [ORKA-ENGINE]
- Tool: **UTM**
  - Licence: Apache-2.0 [UTM-LICENSE]
  - Cost 2 Macs: 0
  - Cost 10 Macs: 0
  - Notes: Secondary for unattended CI; no advantage over Lima found

- Tart cost: the former price page `tart.run/licensing/` answers 404; Cirrus Labs writes "We have also stopped
  charging licensing fees for them" [CIRRUS].
  The old licence (Fair Source 0.9, 100 CPU cores) applies according to a
  secondary source [CLODPOD-88] still to 2.32.1.

### 8.3 Technique
- Image from Apple's restore image (IPSW): load IPSW, create `VZMacPlatformConfiguration` and auxiliary storage, run
  `VZMacOSInstaller` [APPLE-INSTALL].
  Lima's template uses `UniversalMac_27.2_26B123_Restore.ipsw` with its SHA-256
  [LIMA-MACOS-TPL]; the digest is pinned (recommendation).
- From macOS 27, `VZMacGuestProvisioningOptions` sets user, password, auto-login and SSH, only at the first start
  after the restore [APPLE-PROVISIONING].
  Tart offers it since 2.33.0 (`--provisioning-opts`); in Lima the switch is
  open [LIMA-5516].
  Lima 2.3 (2026-11-06) can suppress the first-login assistant [LIMA-RELEASES-API].
- Lima limits for macOS guests: the video display cannot be switched off [LIMA-4614] (open), no automatic port
  forwarding, no own CA certificates, no passwordless `sudo`; the password lies in the guest at `~/password`
  [LIMA-MACOS].
- DFX adjustment: the own-device package removes Lima's macOS guest agent ([HOT-20](../decisions/HOT-20.md)); a
  pool device with macOS VMs needs a Lima build with it.
  Work and golden templates are Ubuntu only (`13-work-vm.md`
  §4).
- Homebrew: template `homebrew-macos` [LIMA-BREW].
  Ready Tart images exist as vanilla, base, xcode, runner
  [TART-IMAGES].
- Size: Xcode about 30 GB, DerivedData 20–30 GB, simulators 50+ GB [OPS]; a Tart base image is about 25 GB download
  [TART-README].
  Tart has stacked disks with a shared base from macOS 27 [TART-FAQ].
- Clone per job: APFS clone, as for Linux.
  The Ubuntu figures (clone 0.044–0.046 s, boot 5.77–5.80 s,
  [M0](../measurements/M0.md)) do **not** apply to macOS.
  **To be measured:** M-10.

- Limit in the macOS guest: Nested virtualization
  - Finding: Only for Linux guests [TART-FAQ]; GitHub names the same Apple limit for arm64 runners [GH-HOSTED]; confirmed by DFX ([KOR-59](../decisions/KOR-59.md) point 14)
- Limit in the macOS guest: Docker
  - Finding: Consequence: no local Linux VM, so no usual Docker service in a macOS guest; GitHub requires Linux for container actions anyway [GH-RUNNER-REF]
- Limit in the macOS guest: GPU/Metal
  - Finding: Paravirtualised and limited [ECLECTIC-2023]; behaviour of the iOS simulator: **To be measured** (M-11)
- Limit in the macOS guest: iCloud / App Store
  - Finding: iCloud from host and guest macOS 15 on a fresh install; a second concurrent clone gets a new identity [APPLE-ICLOUD]; App Store apps do not run according to a secondary source [SCALENINJA].
    No Apple ID for CI
- Limit in the macOS guest: Network
  - Finding: NAT by default; bridging needs the entitlement `com.apple.vm.networking` [APPLE-BRIDGE]
- Limit in the macOS guest: USB
  - Finding: Pass-through in Apple's macOS 27 sample [APPLE-RUN-MACOS]; off for CI
- Limit in the macOS guest: Start without login
  - Finding: Tart: since macOS 15 an unlocked login keychain is needed [TART-FAQ].
    Whether this also affects Lima as a LaunchDaemon: **To be measured** (M-12) – open point

Care: update the host before the guest; rebuild the image on every macOS, Xcode and runner security release, and at
the latest every two to three weeks (§3.3), with digest and fallback version (recommendation, research 2 §3).

### 8.4 Enforcement of the licence limit
- Hard counter: at most **2 macOS VMs per pool device**, counting **every** macOS VM – CI jobs, image builds and
  installation probes (recommendation).
  The framework enforces the same limit (§8.1); the counter avoids a third VM
  failing at start and blocking jobs.
- The limit holds per device of the shared pool.
  Linux VMs, so also all agent VMs, do not count: the framework limits
  macOS VMs only, and Linux VMs have no fixed limit [APPLE-FORUM].
  They still use CPU, RAM and disk (§6.6).
- Placement must know the counter (§6.6): the counter is part of the device's admission, not of the CI controller,
  so that an image build or probe cannot pass it by.
- A slot reserved for image builds lowers job parallelism temporarily to 1.
- Register of all macOS VMs per Mac (licence way 2B(iii), research 2 §7).
- Parallelism: 2 per pool device, i.e. 4 with two and 20 with ten devices, if the device's shares (§6.6) allow it.

### 8.5 Which jobs really need macOS

- Kind: Script tests of the macOS fleet
  - Finding: Only partly: the current job is on its large label for its size (16 workers), not for macOS [OPS].
    Real macOS/BSD needs (`/usr/bin/plutil`, `stat -f` without GNU alternative) in a sample of five tests; several tests are portable or stub `launchctl`, `diskutil`, `plutil`, `sysctl`, `vm_stat`; one test needs Docker and aborts in CI without it [OPS].
    The list is **not complete** (BSD `sed`/`date`, bash 3.2)
- Kind: Deploy, drift, connector installation
  - Finding: Change or inspect the concrete host (`launchctl`/`plutil`) → host-bound (§1.3), not in a VM
- Kind: A main-suite alarm job
  - Finding: Uses `/usr/bin/lockf` [OPS]; replaceable, no real macOS need
- Kind: `DFXswiss/agent` workflows
  - Finding: No macOS need: every job runs on a GitHub-hosted Linux runner (`runs-on` in `.github/workflows/`, read on 2026-12-30); public repository
- Kind: `DFXswiss/realunit-app` golden tests
  - Finding: Current location to be clarified ([OPS], D-17)
- Kind: RealUnit app tier 3 (iOS simulator, Maestro)
  - Finding: Needs Xcode and simulator runtime [OPS]; **Unsure:** today's workflow, repository not checked out
- Kind: iOS simulator, `flutter build macos` in general
  - Finding: Need full Xcode

- Goldens: their pixel equality depends on fixed hardware [OPS]; in VMs the baselines must be regenerated and checked
  for stability.
- The script-test job does not run unchanged in a macOS VM (it needs Docker, which a macOS guest cannot run); the job
  must be split.
- Recommendation: move the Linux-capable parts to Linux first (the four `stat` places are small changes); keep a small
  macOS core suite, because a Linux-only run would hide differences to the macOS fleet.
  **To be measured:** M-14.

### 8.6 Recommendation (not decided, D-19)

| Point | Recommendation |
|---|---|
| Tool | **Lima**, matching the existing runner and licence model; version and IPSW digest pinned |
| Alternative 1 | **Tart**: more mature for macOS CI, Softnet, stacked disks; price: second tool, FSL, keychain question |
| Alternative 2 | Anka or Orka Engine if support is needed; request an offer |
| Licence way | 2B(iii), DFX repositories only, purpose development and test, register of all VMs per Mac |
| Allocation | Hard counter 2 per device, all macOS VMs count |
| Hardware | Pilot on one pool device with two VMs; then a second device for failure and maintenance (§10.2) |

Order: (1) Linux run of the script tests, (2) split the job, (3) legal review, (4) Lima spike, (5) pilot with one
trusted repository, (6) decision on Xcode and RealUnit.

The recommendation flips (research 2 §7):
- to **Tart**, if spike criterion 1 or 2 (M-12, M-16) fails with Lima, Tart passes it, and FSL is cleared;
- to **GitHub-hosted**, if only the public `DFXswiss/agent` repository needs macOS;
- to **Anka/Orka**, if support or central management matters more than cost;
- to a **dedicated Mac without VM**, if goldens, simulator or real devices are not stable in VMs – no longer available
  without a new rule of the client: it contradicts [E-35](../KONZEPT.md#e-35) (no own machine) and deviates from the
  interpretation [A20](../KONZEPT.md#a-20) (VM per job); such jobs would be reported as not movable;
- to **no macOS VM at all**, if almost nothing remains after the split;
- to **stop**, if the legal review denies 2B(iii) for the installation type.

The concept of macOS VMs for iOS release builds on any runner device, which takes up this recommendation, is proposed in [ADR-2240](../adr/2240-a-macos-vm-as-a-further-vm-kind.md) (2026-12-23).

## 9. Security

### 9.1 GitHub guidance [GH-SECURE]
- Self-hosted runners should "almost never" be used for public repositories; private repositories are affected too
  when someone can fork and open PRs.
- JIT reduces the risk but replaces no clean environment; reused hardware can leak data.
- `pull_request_target` must not check out foreign code.
- Runner groups limit the damage.
- Fork approvals that wait more than 30 days expire [GH-FORK-APPROVE].
- Public fork PRs: not self-hosted, only after A38 approval in class U, or all in class U – decision D-6.
  Whether the
  former way (fork PRs of the private product repository on GitHub-hosted runners [OPS]) is still allowed under DFX's "no hosted" rule is
  part of D-6.

### 9.2 Fork PRs and the A38 guard

- Required today (`docs/a38-guard.md`): The guard never checks out PR code (`:3`)
  - Consequence for the service: Own pool B, separate from U
- Required today (`docs/a38-guard.md`): Approval only for the first held `pull_request` runs at the current head/merge commit, after the report and the review rule (`:154-159,178`)
  - Consequence for the service: The service **never approves** runs itself
- Required today (`docs/a38-guard.md`): A held run is `completed/action_required` (`:178`)
  - Consequence for the service: Only actually assigned jobs start; never a start from run lists
- Required today (`docs/a38-guard.md`): Approval is no test result (`:156,182`)
  - Consequence for the service: Monitoring separates "approved" from "green"
- Required today (`docs/a38-guard.md`): Head/base are checked again before the POST; a residual race remains (`:184`)
  - Consequence for the service: VM isolation must hold even after a wrong approval
- Required today (`docs/a38-guard.md`): Same-repository PRs get no fork approval (`:159`)
  - Consequence for the service: Approval is no general protection
- Required today (`docs/a38-guard.md`): Workflow changes are policy migrations (`:124,130`)
  - Consequence for the service: Label changes need maintainer approval, also in a guard-docs change set that touches only `.github/workflows/a38-guard.yml` and/or markdown (`docs/a38-guard.md:133`); the pool B switch also needs its own review

### 9.3 Guest → host isolation
- Present: slot account per VM, pf anchor fail-closed, no mounts and no forwards (`13-work-vm.md` §6.1, §6.2, §6.5).
- Known limit: the per-account pf filter does not attribute every packet; a program in a VM can reach, with single
  connections, the device's loopback services, the site network and – while the Cloudflare client is disconnected –
  the internet with the site address ([13 §6.6](13-work-vm.md#66-known-limit-of-the-per-account-filter)).
  The
  operator accepted this for work VMs on 2026-11-24.
- Consequence for class U: foreign PR code runs on the devices that hold workgroup plaintext
  ([E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36)), as far as it runs self-hosted
  ([E-34](../KONZEPT.md#e-34); public fork PRs: D-6).
  The research's way out, an own CI device separated from
  workgroup plaintext, is excluded by E-35 and E-36 (D-5), also inside the platform: this co-residency is the client's
  decision and a risk carried knowingly (§15).
  What that separation would have given can only come from the boundary
  of the VM.
  **Gate U** (recommendation, not decided: D-7,
  D-20) – class U should run on a pool device only after all of:
  1. a boundary by **interface** instead of the per-account filter with its known limit, built for the CI VMs of the
     device;
  2. `networkOpts.hostLoopback: false` in the CI templates (Lima 2.3, vz only, not with `user-v2`; it does not protect
     the site network, hence point 1 [LIMA-TPL-2.3]).
     `images/workvm.yaml` does not set it and requires only Lima 2.2.0
     (`:9`);
  3. the attack tests M-6 and M-21 passed on this device (and M-18 for macOS guests).
     These tests themselves run with
     the platform's own test code and agent VMs of a test workgroup only.
- Gate U goes beyond the boundary of today's work VMs; whether it is ordered is the client's decision
  ([E-25](../KONZEPT.md#e-25), D-20), and accepting the known limit stays an open option for every class (D-7 (a)).
  **Proposed** default: class U does not start before D-20 is decided.
  The recommendation does not cover classes B, T
  and P; whether the boundary also applies to them is D-7.
- How the interface boundary is built (per-VM interface, VLAN, separate physical network) is D-7.
  Tart's Softnet filters
  privately addressed traffic but allows the vmnet gateway and needs root at start [SOFTNET].
- Escape from the VM (hypervisor bug) is out of scope of the platform; damage is limited to the slot account
  (`docs/platform/security/work-vm-threat-model.md`).
  On a shared device that account lies next to agent VMs and the
  runner; this residual risk follows from E-35 and E-36 and gate U does not remove it.
- The same threat model (`docs/platform/security/work-vm-threat-model.md:35`) adds: since HOT-18 the Lima `_config`
  belongs to the slot account, so such an escape can also leave an `override.yaml` for that slot's later VMs.
  Slot
  accounts are reused between jobs within a class; an escaped class U job could thus influence later U jobs in the same
  slot, also of other repositories.
  `_config` is not the only carrier: an escaped job controls the whole slot account –
  its home `/var/agent-workvm/<account>` (0700, `13-work-vm.md` §6.1) and **every** state a macOS account can hold
  outside it.
  Examples, expressly not exhaustive: its crontab (`/usr/lib/cron/tabs/<account>`) and `at` jobs, jobs in
  its launchd user domain (`user/<uid>`, via `launchctl submit` or `bootstrap`), its folders under
  `/private/var/folders/…`, files it owns in `/tmp`.
  Such state can restart processes after the account's processes
  were killed and survives recreating the home; state bound to the account name also survives recreating an account
  of the same name.
  The state of an account cannot be enumerated conclusively, so no list of items to clean is
  complete.
  The work VM boundary stops slot processes only when the pf hook is lost (`13-work-vm.md` §6.3,
  `:192-193`), not between jobs.
  A root-owned or read-only `_config` is no remedy: `limactl start` then fails with
  `_config/networks.yaml: permission denied`, which is why HOT-18 replaced the root-owned `_config`
  (`docs/platform/decisions/HOT-18.md` point 5, `src/agent_runner/workvm/accounts.py:21-24`).
  **Recommendation**
  (part of D-20, not decided): the CI accounts have two mandatory properties; how they are achieved is left to the
  build.
  - **(a) Nothing of a CI job carries over** into a later job or onto the device: neither processes nor files nor any
    other state of the account the job ran under (examples, expressly not exhaustive: the home with Lima `_config` and
    `override.yaml`, crontab and `at` jobs, the launchd user domain, `/private/var/folders/…`, `/tmp`).
    Because the
    state of a macOS account cannot be enumerated conclusively, the obvious implementation is an own account per job
    that is torn down completely afterwards; a root-owned `_config` is excluded by HOT-18 (see above).
  - **(b) Every account is covered by the work VM boundary before its first process**: pf rules per UID, wrapper and
    sudoers allow-list (`13-work-vm.md` §6), fail-closed; at teardown these entries are removed.
  - How this is built (creating and deleting accounts, port assignment, parallelism, teardown without blocking work VM
    allocations) is open and part of D-20.
    The recommendation sets no ordering that restricts parallel CI VMs or work VM
    allocations.
- Separation between agent VMs and CI VMs on one device:
  - Slot accounts, Lima homes and pf rules are separate per workload kind and, within CI, per class; an account is
    never reused across them.
  - Nothing writable is shared: no cache, volume, package proxy store, Docker layer store or warm VM (§9.5).
    CI images
    and the work image are separate images; a clone shares blocks only with its own read-only image.
  - Side channels (shared CPU caches, memory bandwidth, timing of disk and network) remain between VMs of one host.
    No
    countermeasure was researched; the effect is **unsure** and the risk is listed in §15.
    D-24 covers co-residency
    of classes, not of workload kinds, which E-35 and E-36 set.
  - Exhaustion: CI has budgets for CPU, RAM and slot accounts (§6.6), each VM bounded by its own disk size with the hub's allocation of the measured free disk behind the runner's last check (no volume quota since #1855), a wall-clock
    limit per job, and a limit on egress.
    Work VMs have no bandwidth limit today (`13-work-vm.md` §6.2), so one is
    needed for CI (`CI_EGRESS_LIMIT`, to be measured, M-7).
- macOS guests: no shared folders, no SSH agent, no clipboard, no USB, no Docker socket; SSH over vsock for macOS
  guests: **To be measured** (M-13).

### 9.4 Egress
- Present for work VMs: only through the device's Cloudflare client, private ranges and port 25 blocked
  (`13-work-vm.md` §6.2, §6.3); no destination list, no bandwidth limit (`13-work-vm.md` §6.2).
- Minimum set for runners: GitHub API, `*.actions.githubusercontent.com`, `codeload`, results and blob storage,
  release and package domains [GH-RUNNER-REF]; GitHub requires at least 70 kbit/s and port 443 outbound
  [GH-RUNNER-REF].
  Pure IP lists do not fit these wildcards (conclusion of research 1).
- Only free Cloudflare plans come into question: [E-10](../KONZEPT.md#e-10) excludes paid plans also for other
  purposes, so CI VMs too.
  Open is only whether E-10's rule on outgoing addresses (shared provider addresses only)
  applies to CI VMs, or an own CI rule, or a domain allow-list through a proxy, and the destination list: decision
  D-8.
  Volume and IP allow-lists of target services
  are to be checked; the tunnel MTU is 1300 (`13-work-vm.md` §6.3).
  **To be measured:** M-7.

### 9.5 Caches

- Variant: GitHub cache
  - Assessment: Scope rules exist (PR caches limited to the merge ref), content unsigned and unchecked; low-trust triggers can poison [GH-CACHE]; egress volume
- Variant: Pre-warmed in the image
  - Assessment: Safest local way: read-only per release
- Variant: Read-only pull-through proxy (npm, apt, registry)
  - Assessment: Fast; needs a network exception at the outside boundary
- Variant: Writable layer cache per class and repository
  - Assessment: Only T; never U → T
- Variant: Shared writable volume
  - Assessment: Rejected
- Variant: Any cache shared between agent VMs and CI VMs
  - Assessment: Rejected, also read-only from the other side (§9.3)

Today there is no dependency cache across runs (`13-work-vm.md` §12.2).
Comparison from the former host: `npm ci`
1.0 min hosted, 0.6 min in steady state [OPS].

### 9.6 Secrets per class
- The platform puts no credential into work VMs ([ADR-059](../adr/059-work-vm-on-request.md)), except the vault items the owner released for that task (ADR-904 decision 3, ADR-101 section S1c: one task, at most 8 hours, in a tmpfs for the job that names them, masked in its output); CI hands over the JIT
  configuration, `GITHUB_TOKEN` and workflow secrets – a new data class.
- U: never secrets – as a **requirement on the repository**, not as a property of the runner.
  GitHub withholds
  secrets only from fork PRs; workflows of PRs from the same repository and of pushes to unprotected branches receive
  repository and organisation secrets and a `GITHUB_TOKEN` with the default permissions [GH-SECRETS], [GH-SECURE].
  Runner group, scale set and VM pool (§5) cannot prevent that; the VM receives `GITHUB_TOKEN` in any case (B4,
  §6.5).
  Preconditions per repository that runs U jobs:
  - secrets only in environments that are bound to protected branches;
  - organisation secrets only for the repositories that need them;
  - `GITHUB_TOKEN` read-only by default ("Workflow permissions"), write rights only per job where needed.

  Without these preconditions, U jobs from the same repository are **not** secret-free.
  Whether the plan offers
  environment protection for the repositories concerned is part of D-9; ordering and checking the preconditions is
  part of D-20; the current settings per repository are part of the stage 0 inventory (§12.2).
- B: only what the guard needs.
  T/P: only with environment protection where the plan offers it;
  short-lived credentials.
  Signing keys never in PR VMs; signed releases on a separate way.
- The token that creates JIT runners needs organisation admin for runners [GH-REST]; it stays with the controller /
  key signer; only `encoded_jit_config` enters the VM.
- Decided (D-4): the app key never lies in a VM or at the hub, only with the controller's own account (an external
  signer stays possible later).
  Former recommendation: a separate account, better an external
  signer (§6.1).

### 9.7 Supply chain
- Manipulated runner, apt or image packages: SHA pins, SBOM, signature, staged rollout (D-15).
- `actions/scaleset` is a preview: pin the version, keep an adapter and a JIT fallback (§15).

### 9.8 Logs without personal data
- [OPS] rule: personal data of DFX customers stays on the designated production system; no log line, metric, trace,
  alert or test data outside it.
- Actions logs go to GitHub; fixtures must be free of personal data; masking is only a safety net under the same
  rule.
- Read `_diag` before deletion, bounded, encrypted and kept briefly.
  Default telemetry: job ID, duration, exit,
  error class, no step content.
  No repository, branch or user names as unchecked metric labels.

### 9.9 Hardening needs an order ([E-25](../KONZEPT.md#e-25))
Protection layers beyond what was ordered are built only after the client decided them.
The measures of this
section that go beyond today's work VM (interface boundary, `hostLoopback: false`, separate network, egress
allow-list, signed images, separate key signer) must be ordered explicitly by the client: decision D-20.
The first two
are the build parts of the recommended gate U (§9.3); nothing is built before the client orders it.
The fork-PR
protection protects third parties and is justified as such under [E-11](../KONZEPT.md#e-11).
[A16](../KONZEPT.md#a-16) (workflows run with the rights of the connected account) needs a sentence on the boundary to
host and CI.

## 10. Hardware requirements

This section describes what a **pool device** must bring for both workloads, agent VMs and CI VMs (§6.6).
Devices are
named by role.
The concrete assignment to the fleet is kept in the operator's internal infrastructure repository.

### 10.1 Every pool device

- Resource: CPU
  - Requirement: Budget for both workloads (§6.6).
    CI: no overcommit (the operator's CI policy forbids it [OPS]) or a measured quota per class (D-10).
    Arithmetic only: without overcommit a device carries at most one 4-core CI VM per four cores, fewer after the host reserve and the agent share; the sustainable mix is **to be measured** (M-5, M-9, M-19, M-20)
- Resource: RAM
  - Requirement: Host reserve (default 32 GiB, [ADR-009](../adr/009-vm-start-under-ten-seconds.md)) plus the agent VMs plus the CI sizes of §7.2 (the package catalogue); RAM figures are no CI capacity: the RAM slots are for both workloads together (budgets per device: [OPS])
- Resource: Disk
  - Requirement: Golden, work and CI images with two generations each, warm-pool clones of both workloads, Docker layers per running VM; 50 GiB reserve per pool entry and disk admission against the measured free disk, which the hub alone allocates (`13-work-vm.md` §7, `contracts/changes/DISK-MEASURED.md`); the work volume without a quota since #1855 (`13-work-vm.md` §6.1)
- Resource: Isolation
  - Requirement: Work boundary installed (`13-work-vm.md` §6), CI slot accounts apart from the work slots; for class U the interface boundary of gate U is recommended (§9.3; open, D-7, D-20)
- Resource: Enrollment
  - Requirement: Enrolled and certified as execution device ([05 §2.1](05-runner.md#21-enrollment), [device certification](../runbooks/device-certification.md)); no other runner service on it except, if D-1 allows one, the deploy runner of §1.3, and that only in the group of class H (§5); without groups pull deployment is recommended (D-1 (c), D-9)
- Resource: Network
  - Requirement: Egress path of §9.4; parallel image pulls through the tunnel (M-7)
- Resource: Continuous operation
  - Requirement: Restart without login (LaunchDaemon), no sleep (as for runner devices)
- Resource: Nested virtualization
  - Requirement: Not needed: Docker runs natively in the Linux guest.
    If ever needed: vz on M3 or newer with macOS 15 or newer, off by default [LIMA-TPL-2.3]; **Assumption:** the current Apple-silicon generation of the fleet meets this

### 10.2 Pool device with macOS VMs

In addition to §10.1; a pool device without these properties carries Linux VMs only.

- Resource: CPU / RAM per VM
  - Requirement: **To be measured**; comparison GitHub M1 runner 3 cores, 7 GB [GH-HOSTED].
    Pilot value (**Assumption**): 4–5 vCPU, 16 GiB, 100 GiB logical
- Resource: Parallelism
  - Requirement: At most 2 macOS VMs per pool device; Linux VMs do not count (§8.4)
- Resource: Disk
  - Requirement: IPSW, two image generations, clones; with Xcode and simulator about 100–110 GB (from the DFX figures of §8.3)
- Resource: Network
  - Requirement: Same rule as Linux aimed for; at least 70 kbit/s and port 443 outbound [GH-RUNNER-REF]
- Resource: macOS version
  - Requirement: Host ≥ guest [LIMA-MACOS]; Lima's current guest image is 27.2 [LIMA-MACOS-TPL].
    A device below that version is updated first (versions per device: [OPS])
- Resource: Continuous operation
  - Requirement: Restart without a person, no sleep; settings per device: [OPS].
    With FileVault, auto-login is not available [APPLE-FV-AUTOLOGIN]; unlocking over SSH from macOS 26 is possible [APPLE-FV-DEP] but an intervention.
    Start without GUI login: M-12
- Resource: Power
  - Requirement: **To be measured** at the mains under two VMs (M-15)

Requirements by device type.
Data, versions and budgets of the concrete devices are kept in [OPS]; which of the
operator's machines become pool devices at which time is D-25:

- Device type: Pool device for Linux VMs
  - Requirement: §10.1; RAM above the host reserve for at least one 4-core VM (arithmetic: 32 + 8 = 40 GiB), otherwise it has no VM capacity
- Device type: Pool device with macOS VMs
  - Requirement: In addition this section; RAM for the pilot value of two macOS VMs above the host reserve (arithmetic: 32 + 2 × 16 = 64 GiB) plus the agent share; the Linux capacity they cost is a question of shares (D-22)
- Device type: Pool device that already runs sessions
  - Requirement: CI only after M-19 and within the shares (§6.6)
- Device type: CI machine that changes into the pool
  - Requirement: Host version ≥ guest (macOS VMs), runner services removed, set up anew before it holds workgroup plaintext (§12.3); heavy jobs: D-11
- Device type: Machine with another role (production services, hub)
  - Requirement: Not assessed here; D-25
- Device type: Work device (a user's computer)
  - Requirement: Excluded by [E-32](../KONZEPT.md#e-32): nothing of agent runs on it except at most one Claude session; no pool device

### 10.3 The pool as a whole
- A profile that only one pool device can run (macOS, large sizes, class U if gate U is ordered) has a
  single point of failure; a second such device for failure and maintenance (recommendation, §8.6).
- A failing device takes agent VMs and CI VMs together; how much free capacity the rest of the pool keeps for that is
  a parameter (`POOL_FAILURE_RESERVE`, D-22).
- The research's argument for an own CI device (separation from workgroup plaintext, research 1) is rejected by
  [E-35](../KONZEPT.md#e-35) and [E-36](../KONZEPT.md#e-36) (D-5); E-36 also excludes an own CI device inside the
  platform.
  The recommendation in its place is gate U (§9.3; open, D-7, D-20).

## 11. Operations

### 11.1 Capacity model
- The model for both workloads is §6.6.
  The capacity is the device's RAM, CPU and disk ([05 §3.4](05-runner.md#34-capacity)); no number of VMs is counted, and the
  report may carry `cpus` (optional, same section).
  The report needs CPU, disk, the macOS counter and the use per workload kind.
- Admission needs a CPU budget: vCPU per workload kind, class and device, no overcommit or a measured quota (D-10).
- The operator's acceptance invariant "at most 20 % runtime deviation under load" [OPS] is the acceptance criterion;
  whether it applies unchanged to VM pools is part of D-10 (M-9).
- Per class: pool size, parallel jobs, oldest waiting age; macOS: the counter of §8.4.

### 11.2 Monitoring

| Metric | Purpose |
|---|---|
| Assigned/running jobs, oldest waiting age per organisation and class | Queue |
| Pickup p50/p90/p95 | Replaces the operator's current pickup metric [OPS] |
| Duration, conclusion, infrastructure errors separately | Error rate |
| Clone, boot, registration and deletion duration | Platform |
| VM without listener, age above the job limit, age in `deleting` | Hangs |
| CPU wait, RAM, disk, swap, egress, each per workload kind | Capacity |
| Share held, borrowed and waiting per workload kind; refused or waiting session starts while CI holds capacity | Displacement (§6.6) |
| Session latencies of §6.6 with the CI share held at that time | Effect on sessions |
| Runner version, deprecation date, app API budget | GitHub duties |
| macOS VM count per device (0–2) | Licence counter |

Present: 15 s sampling and textfile (`05-runner.md` §14, sinks in `08-monitoring.md`) and the work VM series
(`13-work-vm.md` §10).
No repository, branch or user names as unchecked labels.

### 11.3 Failures

- Case: Hub down
  - Today / derived: Sessions keep running, operations wait ([ADR-002](../adr/002-hub-as-coordinator.md))
  - Required: CI loop independent of the hub; status delivered later
- Case: Runner process restarts
  - Today / derived: Every work VM is deleted (`13-work-vm.md` §7, §12.2) = job lost
  - Required: Drain (no new jobs, wait up to a deadline) or takeover of running VMs (D-14)
- Case: Pool device down
  - Today / derived: Running job lost; agent VMs of the device too (device failure, [Idee 44](../KONZEPT.md#k-idee-44))
  - Required: Never repeat silently; other devices serve new jobs of the same labels within their shares; moved sessions compete with CI for the rest (D-22)
- Case: Whole pool down
  - Today / derived: Both workloads stop; a job waits up to 24 h [GH-LIMITS]
  - Required: Alarm much earlier; no CI job may be needed to repair the pool (host-bound way, §1.3)
- Case: Pool full
  - Today / derived: –
  - Required: Queue (§6.6), alarm on the oldest waiting age per workload kind
- Case: GitHub poll down
  - Today / derived: Registered jobs run on (**Assumption**)
  - Required: Backoff, no mass start
- Case: Deletion fails
  - Today / derived: Row stays `deleting`, sweep every minute (`13-work-vm.md` §7)
  - Required: Own prefix; remove the GitHub runner as well

- Double serving: waiting jobs go to any matching online runner; old and new runners may share labels only on
  purpose (§12).
- Active-active: whether two listeners can share one scale-set session is not documented; otherwise a leader lease or
  one set per device.
  **To be measured:** M-8.

### 11.4 Upgrades
- Host before guest (macOS); rolling, image last.
- CI controller upgrade with drain or VM takeover (D-14).
- Image rollout staged: one class first, previous generation kept.

### 11.5 Runner version alarm
- Daily check of the pinned version against the deprecation endpoint (§3.3); alarm well before 30 days; automatic
  image rebuild proposal; emergency build path for a security release that pauses assignments.

### 11.6 Logs
- Job logs live at GitHub.
  Locally: `_diag` bounded and briefly encrypted (§9.8); controller log lines with job ID,
  class, durations and error class only.
- The operator keeps container stdout out of the central log store on purpose [OPS]; CI keeps that line.

## 12. Migration

### 12.1 Necessary changes
1. New labels, **no** reuse of today's labels during the trial.
   Proposal: `agent-ci-u`, `agent-ci-b`, `agent-ci-t`
   plus sizes (the research proposed a DFX prefix; the name is open).
2. Workflows: `runs-on`, Homebrew paths, home-directory paths of the old host, Colima starters and `DOCKER_HOST`
   removed.
3. The runner policy, its exception markers and its exact-match contract test in the infrastructure repository
   [OPS].
4. The canonical preflight of the image builds replaced [OPS].
5. A38 inventory and policy approval where A38 is enforced, also for a guard-docs change set (only
   `.github/workflows/a38-guard.yml` and/or markdown); the pool B switch also needs its own review (§9.2).
6. Runtime tables of the CI runner policy measured again [OPS].

### 12.2 Stages (research 1 §8)

- Stage: 0
  - Content: Inventory of real runners, plans, organisations, labels; secret, environment and `GITHUB_TOKEN` settings per repository against the U preconditions of §9.6; clear the label gap of §1.5; amd64 need.
    Documented as a procedure without production data: [ci/stage0-inventory.md](../ci/stage0-inventory.md)
  - Exit: –
- Stage: 1
  - Content: Test repository, option A, one VM class (Linux, one scale set per repository), attack and failure tests on a pool device; the device serves only a test workgroup with the repository's fixed task (D-12 needs the workgroup of each job's task); admission of §6.6 shared (one admission per device, kind `ci`).
    Built: §17
  - Exit: Uninstall the app
- Stage: 2
  - Content: Shadow operation: copy of a light check (e.g. Dockerfile lint) with a new label, not required, trusted triggers only; M-19 and M-20 on a device with agent VMs of a test workgroup
  - Exit: Switch the workflow off
- Stage: Gate U (recommendation)
  - Content: D-7 and D-20 put to the client; if ordered: interface boundary, `hostLoopback: false`, M-6 and M-21 passed, M-18 for macOS guests (§9.3)
  - Exit: No class U job on the device
- Stage: 3
  - Content: Light PR checks (class U; proposed default: not before D-20 is decided, §9.3); at least 5 runs per load class [OPS]
  - Exit: Label back
- Stage: 4
  - Content: Pool B (A38 guard), then medium jobs of the private product repository
  - Exit: Label back
- Stage: 5
  - Content: Script tests after separating the macOS parts; its heavy jobs after the size decision (D-11)
  - Exit: Label back, while the old runner service still exists
- Stage: 6
  - Content: Image builds with short-lived registry credentials
  - Exit: Label back, while the old runner service still exists
- Stage: 7
  - Content: Infrastructure plans/applies and tunnel tokens only after remote state and a credential concept
  - Exit: Manual way
- Stage: Never
  - Content: Host-bound jobs (§1.3)
  - Exit: –

- Shadow operation: side effects (push, comment, deploy) switched off; duplicate runs do not share `concurrency`.
  Without a comparison host for a label, historical values are only a plausibility check.
- Infrastructure plans on PRs execute PR code (class U, §5) and get no provider credentials.

### 12.3 Today's CI machines into the pool ([E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36))
One machine at a time, each only after the jobs it serves have a working place in the pool or a stage above is done
for them:

- Step: a
  - Content: Inventory: which labels and host-bound jobs the machine serves; data on it (state, caches, credentials, §1.2) moved or declared dispensable
  - Way back: –
- Step: b
  - Content: Reduce its runner slots while stages 3 to 6 move its jobs; no label served by old and new runners except on purpose (§11.3)
  - Way back: Slots back
- Step: c
  - Content: Remove the runner services, their accounts, caches and credentials; only the deploy runner of §1.3 stays until D-1 is decided (open deviation).
    Check for class H (§5): its group admits only the one repository and the protected workflow refs, no workflow with a PR trigger, and a test PR with a changed `runs-on` does not reach it
  - Way back: Reinstall the services
- Step: d
  - Content: Operating system to the required version (§10.2); the device is set up anew before it holds workgroup plaintext (recommendation); then work boundary and CI slot accounts installed
  - Way back: –
- Step: e
  - Content: Enroll and certify as execution device only after D-1 is decided; if D-1 does not allow a deploy runner on an execution device, it is removed first (pull deployment, D-1 (c)); first without workgroups, with class B/T load; then M-19 and M-20 with agent VMs of a test workgroup
  - Way back: Decertify
- Step: f
  - Content: Both workloads within the shares; class U as decided in D-7/D-20 (recommendation: only after gate U on this device)
  - Way back: Share of the kind to 0

The last machine outside the pool is gone when every label of the inventory is served by the pool or listed as
host-bound.
Machines with other roles: D-25.

### 12.4 macOS order (research 2 §7)
(1) Linux run of the script tests (M-14), (2) split the job, (3) legal review (D-21), (4) Lima spike (M-12, M-16 to
M-18, M-9), (5) pilot with one trusted DFX repository, (6) decision on Xcode and RealUnit (D-16, D-17).

### 12.5 Host-bound jobs
Decided (D-1 (c), 2026-11-27): signed pull deployment without an Actions runner – the target device fetches its update
itself and applies it only after verifying the signature (§1.3).
Until it is built, the deploy runner outside the
platform stays an open deviation against [E-34](../KONZEPT.md#e-34) and [E-35](../KONZEPT.md#e-35)
([KONZEPT part D](../KONZEPT.md#d-offen)).
The pull deployment is a stage of its own, not part of stage 1.

## 13. Open decisions

**Decided by the client:** D-5 by [E-35](../KONZEPT.md#e-35) and [E-36](../KONZEPT.md#e-36); D-1, D-2, D-3, D-4,
D-9, D-12 and D-13 on 2026-11-27 (after the question back, answer „ok, passt so“).
They are decisions within the rules
E-34 to E-36, not new rules.
Where E-35 or E-36 excludes a single option, the row says so.
Everything else is open; its
tendency is the factual assessment of the research reports, not a choice.

**Changed by the client on 2026-11-30**, verbatim: „Actions müssen vollständig über agent laufen, zwingend! kein
Github!!!“
CI runs entirely on agent.dfx.swiss: no GitHub Actions workflow runs any more, neither self-hosted nor
GitHub-hosted.
GitHub is only the place of the code and of the pull requests.
Consequences, recorded in the rows below:

- **D-2 (changed):** no scale set, no runner registration, no JIT configuration.
  On a new head of a pull request
  (polling by the controller, or a webhook of the app) the platform starts the check runs itself as `test.run`
  operations in fresh work VMs ([ADR-080](../adr/080-test-runs-as-operations.md)) and reports each as a commit status
  or check at the head through the GitHub API.
- **D-4 (changed):** the app "agent CI" registers no runners; it reads pull requests and code and writes the statuses
  or checks of its runs, and since 2026-12-06 it opens the release pull requests of the release rules (§18.2).
  Its key
  stays only with the controller on the devices, never in a VM, never at the hub.
- **D-1 (c) (extended):** the release `develop` → `main` also runs through agent: the controller opens the release
  pull request of each release rule of a repository under the repository's fixed task (§18.2), the check runs run on it
  as on every pull request, and after the merge into `main` the platform deploys by signed pull deployment.
  The client
  creates `main` at the live state.
- **D-12, D-13, D-9 stay:** only pull requests started through agent.dfx.swiss are checked (extended on 2026-12-06
  by the release rules of §18.2, see below); billing follows check
  run → pull request → task → workgroup; the Free plan stays.
- The workflows under `.github/workflows/` become superfluous; they are removed in an own pull request under the rule
  for legacy files (R-P.2).

**Extended by the client on 2026-12-06** (owner's order, in translation: "I want CI to run there again", about a
release pull request `develop` → `main` of a configured repository that a person opened on GitHub, which the
controller refused as `pull_request_not_from_agent` and would have held for a Review 1 comment): **D-12 (extended)**:
a repository may name release rules (§18.2); a pull request from the repository's own branch (equal repository IDs,
no fork) with exactly a rule's head and base branch is checked whoever opened it, belongs to the repository's fixed
task (D-13 books it there) and is not held for Review 1.
Every other pull request keeps D-12 as decided.
The security
review of the rule is in §18.2.

The sections of this document that describe GitHub Actions runners (§3, §5 to §8 as far as they concern runner
registration, §11.5, §12, §17.1 to §17.5, §17.9 permissions) describe the replaced trigger; their re-alignment follows
the stages of §18.

**Open point from the decisions (for the client, now without object):** D-4 said the app has "only the right to register runners"; D-12
needs, for a `push` after the merge, the merged pull request of the pushed commit, which GitHub only gives with
`Actions: read` and `Pull requests: read`.
Stage 1 asks for neither: without them push jobs are not taken
(`push_unattributable`, fail-closed, §17.3) and the pull request jobs, scheduled runs and deploys work.
Granting the two
read rights (configuration `push_attribution`) is a decision of the client.

- ID: D-1
  - Decision: Scope, and host-bound jobs (§1.3; not covered by [A20](../KONZEPT.md#a-20))
  - Options: (a) Linux, not host-bound only; (b) plus macOS VMs.
    Host-bound jobs: (c) signed pull deployment without an Actions runner; (d) minimal deploy runner per device outside the platform as an exception to [E-34](../KONZEPT.md#e-34) and [E-35](../KONZEPT.md#e-35), class H (§5); (e) another way the client names
  - Decision or tendency: **Decided 2026-11-27: (a) first, (b) after the spike (§8, §12.4); host-bound jobs (c), signed pull deployment – the target server fetches its update itself, no runner on it.**
    The deviation stays open in [KONZEPT part D](../KONZEPT.md#d-offen) until the pull deployment is built
- ID: D-2
  - Decision: Trigger
  - Options: (a) `actions/scaleset`; (b) webhook + JIT; (c) polling + JIT; (d) fixed JIT stock; (e) no GitHub Actions: the platform starts `test.run` itself on a new pull request head and reports status/checks
  - Decision or tendency: ~~Decided 2026-11-27: (a)~~ **Changed 2026-11-30: (e)** – „Actions müssen vollständig über agent laufen, zwingend! kein Github!!!“; trigger by polling, webhook of the app optional (§18)
- ID: D-3
  - Decision: Location of the controller
  - Options: (a) inside `agent-runner`; (b) sidecar with its own account; (c) separate host (not as a machine outside the platform (E-35), nor as an own CI device inside it (E-36)); (d) hub with KONZEPT change
  - Decision or tendency: **Superseded 2026-12-11 by [E-78](../KONZEPT.md#e-78): no service of its own on a runner device; it moves to the central side.**
    **Decided 2026-11-27: (b)**, an own service with its own account next to `agent-runner` on the pool devices (§17.1)
- ID: D-4
  - Decision: Owner of the CI app and of the key that creates JIT runners, and where that key lies
  - Options: operator; separate service account; external signer
  - Decision or tendency: **Superseded 2026-12-11 by [E-78](../KONZEPT.md#e-78) as far as the key lies on a device.**
    **Decided 2026-11-27: an own GitHub App "agent CI" of DFX, only with the right to register runners, separate from the user app ([ADR-015](../adr/015-github-app-device-flow-rest-only.md)); its key lies only with the controller on the devices, never in a VM, never at the hub.**
    Created by agent.dfx.swiss itself through the app-manifest flow (§17.9).
    **Changed 2026-11-30** („Actions müssen vollständig über agent laufen, zwingend! kein Github!!!“): no runner registration; the app reads pull requests and code and writes the statuses or checks of the platform's own check runs (permissions in §18).
    **Extended 2026-12-06** (owner's order, in translation: "The release PR has to be created by itself; there is a dedicated workflow for it; that has to be activated again via agent.dfx.swiss" - "It does not matter how we do it.
    It simply has to work."): the app also opens the release pull request of each release rule (Pull requests: write, §18.2, §18.4)
- ID: D-5
  - Decision: Hardware
  - Options: Were: (a) share the productive runner device; (b) idle runner device as own CI host; (c) repurpose the current macOS CI hosts; (d) mixed
  - Decision or tendency: **Decided by [E-35](../KONZEPT.md#e-35) (2026-11-25) and [E-36](../KONZEPT.md#e-36) (2026-11-26): one shared pool; CI jobs, also with foreign PR code, run on the same devices as the work VMs.**
    The research's tendency to an own CI host (separation from workgroup plaintext) is rejected, also as an own CI device inside the platform; reason: E-35 and E-36.
    What follows for class U is open (D-7, D-20; recommendation: gate U, §9.3).
    Shares: D-22
- ID: D-6
  - Decision: Public fork PRs (Linux and macOS) and who approves
  - Options: (a) not self-hosted; (b) only after A38 approval in U; (c) all in U
  - Decision or tendency: open; the service never approves itself
- ID: D-7
  - Decision: pf residual risk
  - Options: (a) accept for CI, per class (U, B, T, P); (b) `hostLoopback: false` + interface/VLAN boundary before start; (c) own physical network in addition.
    Includes: how the interface boundary is built
  - Decision or tendency: (b); for class U recommended as gate U (§9.3)
- ID: D-8
  - Decision: Egress: rule on outgoing addresses and destination list (only free Cloudflare plans, [E-10](../KONZEPT.md#e-10); §9.4)
  - Options: (a) adopt E-10's rule on outgoing addresses; (b) own CI rule – must work without a paid plan; (c) domain allow-list through a proxy – must work without a paid plan
  - Decision or tendency: open
- ID: D-9
  - Decision: GitHub plan
  - Options: (a) Team for runner groups; (b) Free with repository runners – cannot meet §5 within one repository: then a repository may carry only one class, otherwise (b) is not viable; (c) Enterprise; in each case: does the plan offer environments bound to protected branches for the repositories with U jobs (§9.6)?
  - Decision or tendency: **Decided 2026-11-27: (b) Free stays, repository runners.**
    With D-12 no foreign PR code runs, so one class per repository suffices (§4.2)
- ID: D-10
  - Decision: CPU and runtime invariant
  - Options: (a) no overcommit; (b) measured quota per class; does the 20 % invariant apply to VM pools?
    Which CPU ratio holds for agent VMs on the same device?
  - Decision or tendency: open, after M-5/M-9/M-19
- ID: D-11
  - Decision: Heavy jobs
  - Options: (a) larger profile; (b) split jobs; (c) keep the current large host – excluded as a machine outside the platform (E-35), and as an own CI device inside it (E-36)
  - Decision or tendency: open between (a) and (b)
- ID: D-12
  - Decision: Model in KONZEPT
  - Options: (a) infrastructure workload without task; (b) technical organisation/workgroup; (c) own product next to the platform – **excluded by [E-35](../KONZEPT.md#e-35)**; plus the CI-guest clarification of §7.3 and the job audit of §6.4
  - Decision or tendency: **Decided 2026-11-27: none of (a)–(c); a CI job runs only when its pull request was started through agent.dfx.swiss, and belongs to that pull request's task** (wording and confirmations in §6.4): push after the merge → the merged pull request's task; scheduled runs and deploys → a fixed task per repository in its workgroup;
    a pull request a person opens on GitHub does not run.
    **Extended 2026-12-06:** a release rule of the repository (§18.2) serves the release pull request from the repository's own branch, whoever opened it, under the fixed task and without the Review 1 hold
    **Extended 2027-01-01:** the hub's own CI controller runs the light checks of a pull request no task leads as well (§18.1c, [ADR-1921](../adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md))
- ID: D-13
  - Decision: Billing
  - Options: (a) internal exemption; (b) internal cost centre
  - Decision or tendency: **Decided 2026-11-27: neither; billing follows CI job → its pull request → its task → the workgroup the task is in** (wording in §4.3; §17.6).
    Since 2026-12-06 a release rule's pull request is billed to the repository's fixed task (§18.2)
- ID: D-14
  - Decision: Upgrade
  - Options: (a) drain; (b) VM takeover
  - Decision or tendency: **Decided 2026-12-30 for the checks of §18: (b)** ([ADR-1929, amendment](../adr/1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md)); open for the GitHub jobs of §17
- ID: D-15
  - Decision: Trust in the golden image
  - Options: (a) digest + SBOM; (b) also signed; (c) reproducible build
  - Decision or tendency: open
- ID: D-16
  - Decision: Who counts as own use for macOS
  - Options: RealUnit and 21gifts own use or third party; customers of agent.dfx.swiss excluded until legal review
  - Decision or tendency: customers excluded
- ID: D-17
  - Decision: RealUnit goldens
  - Options: where they run today; whether they move into VMs
  - Decision or tendency: clarify first (§8.5)
- ID: D-18
  - Decision: Experimental Lima feature in production
  - Options: yes, pinned with spike; no
  - Decision or tendency: depends on M-12, M-16
- ID: D-19
  - Decision: macOS tool
  - Options: Lima; Tart; Anka/Orka; GitHub-hosted; dedicated Mac without VM (excluded by E-35 as an own machine; deviates from A20, §8.6)
  - Decision or tendency: Lima, Tart as fallback (§8.6)
- ID: D-20
  - Decision: Hardening order ([E-25](../KONZEPT.md#e-25))
  - Options: order the hardening expressly: which of §9.3–§9.7 and of the separation per class of §5 (own runner group, scale set, VM pool and slot accounts per class) the client orders before which stage; includes the recommended gate U (§9.3) with its two build parts: order it, order parts of it, or not;
    includes the recommended properties (a) and (b) of the CI accounts (§9.3: nothing of a job carries over; every account covered by the work VM boundary before its first process) and how they are built; includes the repository preconditions for class U (§9.6: secrets only in environments bound to protected branches, organisation secrets only where needed, `GITHUB_TOKEN` read-only by default)
  - Decision or tendency: order gate U before stage 3; proposed default: class U does not start before this decision, and not in a repository that misses the §9.6 preconditions
- ID: D-21
  - Decision: Legal review of the Apple licences
  - Options: 2B(iii) for the installation type (DFU/IPSW), governing law, intra-group charging, Xcode in a guest
  - Decision or tendency: review on the original text before the macOS pilot
- ID: D-22
  - Decision: Shares of the pool (§6.6)
  - Options: values of `MIN_SHARE`, `MAX_SHARE`, `HEADROOM_INTERACTIVE`, organisation and class shares, `LATENCY_BUDGET`, `POOL_FAILURE_RESERVE`; order between workload kinds; may CI demand stop idle agent VMs? how much Linux capacity may the pilot device give up for macOS VMs?
  - Decision or tendency: open, after M-19/M-20
- ID: D-23
  - Decision: Where CI placement is decided
  - Options: (a) each device offers only its own free capacity to GitHub; (b) one leading controller for all devices; (c) hub (metadata rule, D-3)
  - Decision or tendency: open, after M-8
- ID: D-24
  - Decision: Class U at the same time as T/P on one device
  - Options: (a) allowed with separate slot accounts; (b) never at the same time; (c) U only on some pool devices, which still carry agent VMs (a device for CI alone is excluded by [E-36](../KONZEPT.md#e-36))
  - Decision or tendency: open
- ID: D-25
  - Decision: Which operator machines become pool devices, and when
  - Options: machines with production services, the hub device, small machines: (a) all, in an order; (b) machines with another role stay outside as no runner machines (for machines with production services this contradicts [E-35](../KONZEPT.md#e-35) and needs a new rule of the client; keeping the hub device out of the CI pool does not, its capacity already belongs to agent.dfx.swiss);
    work devices are excluded by [E-32](../KONZEPT.md#e-32) and are no option
  - Decision or tendency: open; E-35 names the whole server capacity
- ID: D-26
  - Decision: Trust class model (§5)
  - Options: (a) the five classes U, B, T, P, H of §5; (b) fewer classes; (c) another split
  - Decision or tendency: (a) (research 1 §4.2)

## 14. Measurements before building

- ID: M-1
  - Measurement: JIT lifetime and waiting
  - Procedure: In a test organisation create JIT configurations; delay the start by 1, 10, 60 and 180 min; record the behaviour
  - Acceptance: The usable delay is known and documented; D-2 option (d) assessable
- ID: M-2
  - Measurement: Rate limits of `generate-jitconfig`
  - Procedure: Increase requests; read the rate headers
  - Acceptance: Budget per organisation and hour known; class limits set below it
- ID: M-3
  - Measurement: Usage per organisation
  - Procedure: Usage report and minutes of one month per organisation
  - Acceptance: Cost risk at USD 0.002/min known
- ID: M-4
  - Measurement: Linux start latency
  - Procedure: 50 clones each cold/warm: request → boot → Docker ready → runner online → first step; p50, p95, maximum at 1, 5, 10, 20 parallel VMs
  - Acceptance: Values documented; pickup target set from them
- ID: M-5
  - Measurement: Job sizes
  - Procedure: Coverage, E2E and script tests in 4/8, 8/16 and 16/32; CPU wait, RSS, disk throughput
  - Acceptance: Each job has a size; D-10/D-11 decidable
- ID: M-6
  - Measurement: Loopback and boundary
  - Procedure: `hostLoopback: false` with vsock SSH, Docker DNS and egress; then the work VM attack tests including the site network
  - Acceptance: All work VM attack probes pass; site network unreachable; part of gate U (§9.3)
- ID: M-7
  - Measurement: Egress throughput
  - Procedure: Cloudflare throughput with parallel image pulls (tunnel MTU 1300)
  - Acceptance: Throughput and failure behaviour documented; D-8 decidable
- ID: M-8
  - Measurement: Two listeners and offered capacity
  - Procedure: Start two listeners; kill one hard; record the behaviour; let a listener offer less capacity than jobs wait, down to zero
  - Acceptance: Active-active, leader lease or one set per device decided on facts; no job is taken without a reservation (§6.6); D-23 decidable
- ID: M-9
  - Measurement: Runtime deviation under load (spike criterion 5)
  - Procedure: Repeated runs of a reference job idle and under full pool load
  - Acceptance: Deviation at most 20 % [OPS]
- ID: M-10
  - Measurement: macOS start time and disk
  - Procedure: 10 cold and 10 cloned starts: time to SSH and to "runner online" (median, p95); `du` of base and clone after one job
  - Acceptance: Values documented
- ID: M-11
  - Measurement: GPU/simulator in the macOS guest
  - Procedure: Run simulator and golden tests in the guest
  - Acceptance: Stable or documented as unstable (flips §8.6)
- ID: M-12
  - Measurement: Start without GUI login (spike criterion 1)
  - Procedure: Lima macOS guest as LaunchDaemon after a host restart without GUI login, despite the forced display
  - Acceptance: VM starts and takes a job without a person
- ID: M-13
  - Measurement: vsock SSH for macOS guests
  - Procedure: Connect over vsock; hand over a JIT configuration on stdin
  - Acceptance: Works without forwarded TCP ports
- ID: M-14
  - Measurement: Script tests under Linux
  - Procedure: Run the whole list (254 commands on 2026-11-06 [OPS]) once under Ubuntu; classify every failure
  - Acceptance: Every failure classed as portable, small fix, or real macOS need
- ID: M-15
  - Measurement: Power
  - Procedure: Mains measurement with two macOS VMs under load
  - Acceptance: Value documented for the device role
- ID: M-16
  - Measurement: Clone, boot and JIT stability (spike criterion 2)
  - Procedure: 50 runs clone → boot → JIT registration → job → deletion
  - Acceptance: 50 runs without residue (VM, disk, GitHub runner)
- ID: M-17
  - Measurement: Two parallel clones (spike criterion 3)
  - Procedure: Two macOS clones at once
  - Acceptance: No identity or network conflict
- ID: M-18
  - Measurement: macOS network boundary (spike criterion 4)
  - Procedure: From the guest: host, LAN, other VM, site address
  - Acceptance: None reachable; part of gate U for macOS guests (§9.3)
- ID: M-19
  - Measurement: Session latency next to CI load
  - Procedure: The criteria of §6.6 on one pool device with agent VMs of a test workgroup: without CI, then with rising CI share up to the maximum (Linux, then with two macOS VMs)
  - Acceptance: Deviation per CI share known; `LATENCY_BUDGET` and the shares settable (D-22)
- ID: M-20
  - Measurement: Admission and placement under mixed load
  - Procedure: Concurrent requests of all workload kinds and sizes on a full pool; large profiles, borrowing and return of shares, one device taken away
  - Acceptance: No budget exceeded, no running VM stopped, no third macOS VM; waiting times and fragmentation documented
- ID: M-21
  - Measurement: Separation of the workloads (gate U)
  - Procedure: From a class U VM: other CI classes, work VMs, session VMs, the runner's services, host loopback and slot files; exhaustion of CPU, RAM, disk, egress; continuous prober as in `13-work-vm.md` §6.6, in every state of the Cloudflare client
  - Acceptance: Nothing reachable, also not intermittently; quotas hold; no CI file or cache visible from an agent VM and vice versa

## 15. Risks

- Risk: Access to host or site network
  - Path: Foreign code uses the pf attribution gap (§9.3)
  - Countermeasure: Recommended gate U (§9.3; open, D-7, D-20): interface boundary, `hostLoopback: false`, attack tests (M-6, M-18, M-21)
- Risk: Deploy runner reached by other workflows
  - Path: Class H runs persistently on the host of a pool device; a label or a changed `runs-on` in a PR targets it
  - Countermeasure: Own group with one repository and protected workflow refs, no PR trigger; without groups pull deployment (§5, D-1 (c), D-9); check in §12.3 step c
- Risk: CI load displaces sessions
  - Path: CI VMs hold capacity or slow the device; session starts wait or fail
  - Countermeasure: Shares, headroom, latency budget, stop of new CI VMs (§6.6, M-19); displacement metrics (§11.2)
- Risk: Co-residency of foreign code with workgroup plaintext (**carried knowingly**)
  - Path: CI jobs with foreign PR code run on the devices that hold workgroup plaintext; this is the client's decision ([E-36](../KONZEPT.md#e-36)), not an oversight, and no own CI device separates them
  - Countermeasure: The client carries this risk by E-36; the countermeasures stay a recommendation: gate U (§9.3; open, D-7, D-20), separation rules of §9.3, D-24
- Risk: Side channel between workloads
  - Path: Foreign code and workgroup plaintext on one host: CPU caches, timing, hypervisor bug
  - Countermeasure: Nothing writable shared, separate slot accounts (§9.3); the rest is a residual risk of E-35 and E-36, carried knowingly by the client (E-36), named again with D-20.
    Residual risk: after an escape the job controls the whole slot account – its processes, its home (Lima `_config` with an `override.yaml`, other files) and every state a macOS account can hold outside it (examples, not exhaustive: crontab and `at` jobs, jobs in its launchd user domain `user/<uid>`, `/private/var/folders/…`, its files in `/tmp`);
    such state can carry over into later jobs and cannot be enumerated conclusively.
    Recommended: properties (a) and (b) of §9.3 – nothing of a CI job carries over into a later job or onto the device, and every account is covered by the work VM boundary (pf per UID, wrapper and sudoers allow-list) before its first process, fail-closed; how this is built is left to the build (§9.3; recommendation, open, D-20).
    The escape from the VM itself (hypervisor bug) stays a residual risk
- Risk: Pool failure hits both workloads
  - Path: Device, egress, update or boundary failure stops sessions and CI together
  - Countermeasure: Failure reserve, rolling maintenance (one device at a time), repair way without CI (§11.3)
- Risk: Mixing U and T
  - Path: A JIT runner takes another matching job
  - Countermeasure: Groups per class, repository/workflow policy, no shared labels (§5)
- Risk: Theft of the app key
  - Path: Key in the runner process or a VM
  - Countermeasure: Own account or signer, organisation runner permission only, rotation (D-4)
- Risk: Preview breaks
  - Path: Change of `actions/scaleset`
  - Countermeasure: Pin the version, adapter, JIT fallback
- Risk: Fleet takes no jobs
  - Path: Runner older than 30 days or a security pause
  - Countermeasure: Deprecation alarm, automatic image proposal, emergency build (§11.5)
- Risk: Cache poisoning
  - Path: U writes, T reads
  - Countermeasure: Separate classes, pre-warmed image, T without U cache (§9.5)
- Risk: Supply chain
  - Path: Manipulated runner/apt/image package
  - Countermeasure: SHA, SBOM, signature, staged rollout (D-15)
- Risk: CPU overload
  - Path: RAM slots taken as capacity
  - Countermeasure: CPU budget in admission, load test (M-5, M-9)
- Risk: Job loss at upgrade
  - Path: Restart deletes VMs
  - Countermeasure: Drain/takeover, alarm, never repeat silently (D-14)
- Risk: Disk overflow
  - Path: Docker layers, Xcode/simulator, hanging VMs
  - Countermeasure: each VM's own disk size and the hub's allocation of the measured free disk (no volume quota since #1855), reserve, two generations, sweep, disk alarm
- Risk: Cloudflare outage or throttling
  - Path: All VMs fail-closed on one exit
  - Countermeasure: Load test (M-7), capacity alarm, D-8
- Risk: Double serving
  - Path: Old and new runners with the same labels
  - Countermeasure: New labels, controlled cut (§12)
- Risk: Personal data in logs
  - Path: Real test data or error output
  - Countermeasure: Data-free fixtures, short `_diag` keeping, review (§9.8)
- Risk: New GitHub fee
  - Path: Postponed model returns
  - Countermeasure: Measure minutes (M-3), watch the changelog, budget limit
- Risk: Gap before the start
  - Path: Labels without active host (§1.5)
  - Countermeasure: Stage 0; interim solution decided separately
- Risk: Unordered hardening
  - Path: Conflict with [E-25](../KONZEPT.md#e-25)
  - Countermeasure: Decide the protection scope first and enter it in KONZEPT (D-20)
- Risk: Licence misread
  - Path: macOS/Xcode licence interpreted wrongly
  - Countermeasure: Review on the original text, customer jobs blocked (D-16, D-21)
- Risk: Lima macOS guests experimental
  - Path: Feature breaks or changes
  - Countermeasure: Pin, spike, Tart as fallback (D-18, D-19)
- Risk: Third macOS VM blocks jobs
  - Path: Manual VM or image build exceeds two
  - Countermeasure: Central counter, no manual VMs (§8.4)
- Risk: Host update delays guest updates
  - Path: Host must be ≥ guest
  - Countermeasure: Rolling updates, image last
- Risk: Linux move hides BSD failures
  - Path: Only Linux runs remain
  - Countermeasure: Keep a small macOS core suite (§8.5)
- Risk: Tart licence or owner changes
  - Path: Relicensing
  - Countermeasure: Pin versions, keep the Lima way

## 16. Sources

All URLs retrieved on 2026-11-25.
Several pages were read through a summarising fetch tool or a text extractor;
quotations are excerpts and are to be checked against the original before any legal use.

### 16.1 GitHub
- Key: GH-REST
  - URL: https://docs.github.com/en/rest/actions/self-hosted-runners
- Key: GH-RUNNER-REF
  - URL: https://docs.github.com/en/actions/reference/runners/self-hosted-runners
- Key: GH-HOSTED
  - URL: https://docs.github.com/en/actions/reference/runners/github-hosted-runners
- Key: GH-LIMITS
  - URL: https://docs.github.com/en/actions/reference/limits
- Key: GH-REMOVE
  - URL: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/remove-runners
- Key: GH-HOOKS-SCRIPTS
  - URL: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/run-scripts
- Key: GH-WEBHOOK-EVENTS
  - URL: https://docs.github.com/en/webhooks/webhook-events-and-payloads
- Key: GH-WEBHOOK-FAILED
  - URL: https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries
- Key: GH-RATE
  - URL: https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api
- Key: GH-ARC-AUTH
  - URL: https://docs.github.com/en/actions/how-tos/manage-runners/use-actions-runner-controller/authenticate-to-the-api
- Key: GH-APP-PERMS
  - URL: https://docs.github.com/en/rest/authentication/permissions-required-for-github-apps
- Key: GH-ARC
  - URL: https://docs.github.com/en/actions/concepts/runners/actions-runner-controller
- Key: GH-ACCESS
  - URL: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/manage-access
- Key: GH-GROUPS
  - URL: https://docs.github.com/en/actions/concepts/runners/runner-groups
- Key: GH-SECURE
  - URL: https://docs.github.com/en/actions/reference/security/secure-use
- Key: GH-SECRETS
  - URL: https://docs.github.com/en/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions (cited 2026-11-26: secrets and forks; "Workflow permissions" for the `GITHUB_TOKEN` default)
- Key: GH-CACHE
  - URL: https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching
- Key: GH-FORK-APPROVE
  - URL: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/approve-runs-from-forks
- Key: GH-BILLING
  - URL: https://docs.github.com/en/billing/concepts/product-billing/github-actions
- Key: GH-RUNNER-PRICING
  - URL: https://docs.github.com/en/billing/reference/actions-runner-pricing
- Key: GH-PRICING-2026
  - URL: https://github.com/resources/insights/2026-pricing-changes-for-github-actions
- Key: GH-VERSION-1
  - URL: https://github.blog/changelog/2026-09-28-self-hosted-runner-version-enforcement-date-has-moved/
- Key: GH-VERSION-2
  - URL: https://github.blog/changelog/2026-06-12-github-actions-minimum-version-enforcement-timeline-for-self-hosted-runners/
- Key: GH-CHANGELOG-FEB
  - URL: https://github.blog/changelog/2026-02-05-github-actions-early-february-2026-updates/
- Key: GH-RELEASES
  - URL: https://github.com/actions/runner/releases
- Key: SCALESET
  - URL: https://github.com/actions/scaleset, https://raw.githubusercontent.com/actions/scaleset/main/README.md

### 16.2 Lima, Tart, other tools
| Key | URL |
|---|---|
| LIMA-LICENSE | https://raw.githubusercontent.com/lima-vm/lima/master/LICENSE |
| LIMA-TPL-2.3 | https://raw.githubusercontent.com/lima-vm/lima/v2.3.0/templates/default.yaml |
| LIMA-VZ-DRIVER | https://raw.githubusercontent.com/lima-vm/lima/v2.3.0/pkg/driver/vz/vz_driver_darwin.go |
| LIMA-VZ | https://lima-vm.io/docs/config/vmtype/vz/ |
| LIMA-CLONE | https://lima-vm.io/docs/reference/limactl_clone/ |
| LIMA-RELEASES-API | https://github.com/lima-vm/lima/releases, https://api.github.com/repos/lima-vm/lima/releases?per_page=12 |
| LIMA-MACOS | https://lima-vm.io/docs/usage/guests/macos/ |
| LIMA-MACOS-TPL | https://raw.githubusercontent.com/lima-vm/lima/master/templates/_images/macos-27.yaml |
| LIMA-BREW | https://raw.githubusercontent.com/lima-vm/lima/master/templates/homebrew-macos.yaml |
| LIMA-4614 | https://api.github.com/repos/lima-vm/lima/issues/4614 |
| LIMA-5516 | https://api.github.com/repos/lima-vm/lima/issues/5516 |
| TART-LICENSE | https://raw.githubusercontent.com/openai/tart/main/LICENSE |
| TART-README | https://raw.githubusercontent.com/openai/tart/main/README.md |
| TART-FAQ | https://tart.run/faq/ |
| TART-RELEASES | https://api.github.com/repos/cirruslabs/tart/releases?per_page=15 |
| TART-IMAGES | https://raw.githubusercontent.com/cirruslabs/macos-image-templates/master/README.md |
| SOFTNET | https://raw.githubusercontent.com/openai/softnet/main/README.md |
| CIRRUS | https://cirruslabs.org/ |
| CLODPOD-88 | https://github.com/webcoyote/clodpod/issues/88 (secondary source) |
| UTM-LICENSE | https://raw.githubusercontent.com/utmapp/UTM/main/LICENSE |
| ANKA | https://docs.veertu.com/anka/licensing/ |
| ORKA-PRICING | https://macstadium.com/pricing |
| ORKA-ENGINE | https://docs.macstadium.com/orka/orka-engine/orka-engine-30.md |

### 16.3 Apple and macOS virtualization
- Key: APPLE-SLA
  - URL: https://www.apple.com/legal/sla/docs/macOS27.pdf (text read through https://r.jina.ai/https://www.apple.com/legal/sla/docs/macOS27.pdf)
- Key: XCODE-SLA
  - URL: https://www.apple.com/legal/sla/docs/xcode.pdf (text read through https://r.jina.ai/https://www.apple.com/legal/sla/docs/xcode.pdf)
- Key: APPLE-FORUM
  - URL: https://developer.apple.com/forums/thread/845455?answerId=906368022
- Key: APPLE-INSTALL
  - URL: https://developer.apple.com/documentation/virtualization/installing-macos-on-a-virtual-machine.md
- Key: APPLE-PROVISIONING
  - URL: https://developer.apple.com/documentation/virtualization/vzmacguestprovisioningoptions.md
- Key: APPLE-ICLOUD
  - URL: https://developer.apple.com/documentation/virtualization/using-icloud-with-macos-virtual-machines.md
- Key: APPLE-BRIDGE
  - URL: https://developer.apple.com/documentation/virtualization/vzbridgednetworkdeviceattachment.md
- Key: APPLE-RUN-MACOS
  - URL: https://developer.apple.com/documentation/virtualization/running-macos-in-a-virtual-machine-on-apple-silicon.md
- Key: APPLE-FV-AUTOLOGIN
  - URL: https://support.apple.com/102316
- Key: APPLE-FV-DEP
  - URL: https://support.apple.com/guide/deployment/intro-to-filevault-dep82064ec40/web
- Key: ECLECTIC-2022
  - URL: https://eclecticlight.co/2022/08/04/virtualisation-on-apple-silicon-macs-8-how-apple-limits-vms/
- Key: ECLECTIC-2023
  - URL: https://eclecticlight.co/2023/10/26/how-good-is-gpu-access-for-apple-silicon-virtual-machines/
- Key: SCALENINJA
  - URL: https://scaleninja.com/macvisor/virtualization-framework/ (secondary source)

### 16.4 Repository `DFXswiss/agent`
- Concept and rules: [KONZEPT.md](../KONZEPT.md) (E-34, E-35, E-36 and the passages of their "Bezug"; A20, A21).
- Specification: [00-overview.md](00-overview.md) §1, §3; [05-runner.md](05-runner.md) §2.1, §3.1, §3.2, §3.4, §4,
  §10.2, §14; [08-monitoring.md](08-monitoring.md); [13-work-vm.md](13-work-vm.md) §2, §4, §6, §7, §8, §10, §12.
- Design and security: [PLATFORM-DESIGN.md](../PLATFORM-DESIGN.md) §3;
  [work-vm-threat-model.md](../security/work-vm-threat-model.md).
- ADRs: [ADR-002](../adr/002-hub-as-coordinator.md), [ADR-009](../adr/009-vm-start-under-ten-seconds.md),
  [ADR-015](../adr/015-github-app-device-flow-rest-only.md), [ADR-059](../adr/059-work-vm-on-request.md),
  [ADR-062](../adr/062-prepaid-credit-and-usage-billing.md).
- Decisions and checks: [HOT-20](../decisions/HOT-20.md), [KOR-59](../decisions/KOR-59.md),
  [own-device manual check](../manual-checks/own-device.md), [M0 measurements](../measurements/M0.md).
- Outside `docs/platform/`: `docs/a38-guard.md`, `.github/actions/a38-guard/action.yml`, `images/workvm.yaml`,
  `images/workvm/provision.sh`, `.github/workflows/`, `.github/workflows/a38-guard.yml` (removed by ADR-871
  phase 3), `.github/a38.json`.

### 16.5 Operator documentation
[OPS]: the operator's internal infrastructure repository (runner policy, CI runner policy, fleet inventory, host
READMEs, runbooks and records).
It is private; this public document neither names its paths nor its devices.
The
two research reports of 2026-11-25 that this concept is built from cite it line by line.

## 17. Stage 1 as built

Stage 1 of §12.2 after the decisions of 2026-11-27 (§13).
It runs Linux jobs of configured repositories in
throw-away VMs of the shared pool and ties every job to a task.
Contract changes: `contracts/changes/CI-01.md`.

**Replaced in R2 (§18):** after the decision of 2026-11-30 the scale-set trigger of §17.1 to §17.5 and §17.7 (listener,
JIT runners, runner process, rebind, push attribution) was removed from the code; what was built in its place is
§18.1. §17.6 (billing, audit, monitoring) and §17.9 (the app created by agent.dfx.swiss) hold with the changes named
in §18.1 and §18.4.
The text below is kept as the record of the first cut.

### 17.1 Parts and configuration
- **`agent-ci`** (`src/agent_runner/ci/controller.py`, entry point `agent-ci --config <file> [--textfile-dir <dir>]`,
  the same as `python -m agent_runner.ci.controller`):
  the controller, a service of its own under its own macOS account (D-3 (b)).
  Its JSON configuration
  (`src/agent_runner/ci/repos.py`) names the app's client ID and key file, the listener binary, the runner's socket and
  one entry per repository: installation ID, scale-set name (= label), the repository's fixed task (organization,
  workgroup, task and its main session; D-12) and the VM size.
  One scale set per repository (D-9).
- **`agent-ci-listener`** (`cmd/agent-ci-listener`, Go, `github.com/actions/scaleset` pinned in `go.mod`): one process
  per scale set; it holds the message session and speaks JSON lines with the controller.
  It decides nothing (§17.2).
- **The CI area of `agent-runner`** (`src/agent_runner/ci/area.py`, daemon task `ci`): switched on by
  `<HOME>/ci/area.json` (`{socket, gid}`, written by `agent-ci install`, §18.7); a Unix socket with mode 0660 and
  the controller's group
  (`src/agent_runner/ci/link.py`), never a network port.
  A thread beside the runner's main loop serves it (`src/agent_runner/ci/beside.py`): it answers `review` from the hub's records and the hub's `starts` itself, over hub connections of its own, and hands every other operation to the main loop.
- **CI VMs** are work VMs of scope `ci` (`runner.workvm`, migration `0051_ci_vms.sql`): the work image with the
  GitHub runner pinned by version and SHA-256 (`images/workvm/provision.sh`, updates off); a separate `ci-linux-arm64`
  profile (§7) follows when its content differs.

### 17.2 Listener and acquisition
Every message of the service goes to the controller as one `batch` (available, assigned, started, completed jobs and
the statistics); the sidecar acknowledges it only after the controller answered `acquire` with the request IDs to
take, acquires them and reports `acquired`.
The controller asks the sidecar for a JIT configuration (`jit`) and sets
the offered capacity (`capacity`, `SetMaxRunners`: 1 while a CI VM would start on the device, else 0).
The app key is
read by the sidecar from the key file of the controller's account and never leaves the process.

### 17.3 Attribution: job → pull request → task → workgroup (D-12)
`src/agent_runner/ci/attribution.py`:

| Event | Chain | Not taken |
|---|---|---|
| `pull_request` | the number in the job's ref (`refs/pull/<n>/merge`) → the pull request a session created → its task | `ref_unreadable`, `pull_request_not_from_agent` |
| `push` | run → head commit → the pull requests GitHub associates with it (merged first) → the first a session created | `push_unattributable` (without `push_attribution`, §13 open point), `github_unavailable`, `pull_request_not_from_agent` |
| `schedule`, `workflow_dispatch` | the repository's fixed task | – |
| other events (e.g. `pull_request_target`) | – | `event_not_served` |
| repository not configured | – | `repository_not_served` |

A pull request counts only when a session created it (`github.create_pull_request` succeeded, origin `device`); a
pull request a person opened on GitHub or merely linked to a task is not taken - except, in the controller of §18,
the release pull request a release rule names (§18.2, since 2026-12-06).
Neither is one a request only found already
open (its result `existing`), and such a request never takes it over.
The lookup is the runner's own record of the
operation - of several operations of the runner that opened one, the newest counts (a repository name reused after a
deletion or a rename numbers its pull requests anew), and one whose result names another GitHub ID of the pull request
than the controller's `pull_id` opened another pull request and is skipped - and only without one the hub's opaque
link of a pull request created on another device (04-crypto.md section 4.11a), as §18.6 decided and built; the
runner's own record goes before the hub's link, and the link of a session whose own record was skipped for its ID does
not count either.
A job that is not taken is not acquired and stays at GitHub.

### 17.4 VM, capacity and runner process
- `capacity`: `WorkVms.can_start(cpus, kind=ci)` (the cores the check names, §7.2) - ready image and boundary, a free slot account, the device's one admission (`agent_runner.admission`, kind `ci`, fewest active first) and the measured disk room (no quota since #1855).
  The controller acquires a job only while this holds (§6.6: no job without capacity); otherwise the check stays queued at the controller and starts here once `can_start` holds.
  When it does not hold, `capacity` also answers what keeps the VM (`reason`, `area.ROOM_REASONS`: `WorkVms.start_refusal` names `image`, `slot`, the admission's reason `cpu`, `memory`, `disk`, `macos` or `turn`, or `disk` for the disk room); a runner before this answers only `fits`.
  When it does not hold and the controller names the owner, `capacity` asks the hub whether another device of the owner's workgroup has room and answers `elsewhere` (ML-20, §18.1a); the check then runs there.
  The hub still stores no copy of code (ADR-631, addendum of 2026-12-12): the device it is placed on fetches the head from GitHub itself.
- `vm`: `WorkVms.obtain(scope=ci, kind=ci)`; the row names the job's task, workgroup, organization and the session
  that bears its runtime.
  An organization without credit gets none (`credit_exhausted`).
- `run`: the runner starts as a job of the VM's job helper; the JIT configuration goes on standard input into
  `ACTIONS_RUNNER_INPUT_JITCONFIG`, never into an argument on the host.
  The runner area follows it and deletes the VM
  when it exits (`ci_ended`), after 360 minutes (`ci_timeout`, GitHub's default job limit) or when the VM stops
  answering; `end` deletes it at once (`ci_cancelled`).
- GitHub may give an accepted job to another idle runner of the scale set (§3.2): the controller then re-binds the
  rows of both VMs to the job each carries (`rebind`), so runtime follows the right chain.
  A job the controller did not
  accept on one of its runners ends the VM at once (`job_not_accepted`).
- A runner without a job for 600 s is ended (`runner_idle`).
  A restart of the runner deletes the VMs of these jobs (D-14 open for them);
  the job fails at GitHub and is never repeated silently.

### 17.5 Failure handling
Failed steps of a runner start (`vm_refused`, `jit_failed`, `run_failed`) end its VM and are audited.
A listener that
exits is restarted after 10 s. The runner's socket missing (`LinkDown`) means: no capacity, nothing acquired.

### 17.6 Billing, audit, monitoring
- **Billing (D-13):** the runtime meter bills a running CI VM to the second as `runtime` with `vm_kind` `ci` and its
  size to the session its row names (`src/agent_runner/workvm/billing_vms.py`); the hub books it to that session's task
  and workgroup by the price of the size (`agent_hub.billing.outbox.book_runtime`).
  Pull request job → the session that
  created the pull request → its task → its workgroup; scheduled runs and deploys → the fixed task's main session.
- **Audit:** the runner audit action `ci.job` (`contracts/audit/ci.job.json`) with `task_id` (the hub takes the
  workgroup and organization from the task and requires that the device serves it), target `ci_job` with an opaque
  keyed ID (`ci:<24 hex>`, §18.1; the former form `run:<run id>:<request id>` is refused), and the detail `stage`
  (`accepted`, `refused` with result `denied`, `ended`), event, basis, reason, GitHub's result, the VM's cores
  (`cpus`; rows written before the owner rule of 2026-12-14 keep their size name `size`), duration, work
  VM and - for an ended check (JOB-TIMELINE) - its `job_id`, which names the check's memory and CPU timeline
  (08-monitoring.md §4.1; absent from a controller before it).
  Refused jobs are written under the repository's fixed
  task.
  No repository, branch, workflow or person names reach the hub.
- **Monitoring:** `agent_ci.prom` in the textfile directory (offered, accepted by basis, refused by reason,
  deferred, ended by reason, start failures by stage, running, waiting, oldest waiting age, listeners up, pickup, VM
  ready and job duration sums) and the admission's `agent_runner_admission_active{kind="ci"}` /
  `agent_runner_admission_waiting{kind="ci"}`; labels are closed codes only.

### 17.7 Tests
`tests/platform/runner/ci/` against doubles of GitHub: the REST surface of the app (`agent_doubles.ci.github`:
installation tokens from the app JWT, workflow runs, pull requests of a commit, missing permissions, faults) and the
listener sidecar (`agent_doubles.ci.listener`); the runner area with the real PostgreSQL store and the fake Lima of
the work VM tests.
The sidecar has its own Go tests (`cd cmd/agent-ci-listener && go test ./...`).

### 17.8 Not in stage 1
macOS jobs (D-1 (b), after the spike), the signed pull deployment (D-1 (c)), cross-device lookup of pull requests
(built in §18.6), separate CI image profile, gate U and the hardening of D-20, drain or takeover on upgrades (D-14).

### 17.9 The app "DFX Agent" is created by agent.dfx.swiss (`agent-ci setup`)
Ordered by the client on 2026-11-27 ("mach du das mit browser use"): no person creates the app by hand.
DFX's app is
App 6080269, "DFX Agent" (slug `dfx-agent`, bot `dfx-agent[bot]`) since 2026-12-10, before that "DFX agent CI"
(`dfx-agent-ci`); it is also the platform's one GitHub App of [ADR-871](../adr/871-agent-dfx-swiss-the-only-approval-authority.md)
section 1.
Up to that day the manifest's default name was "agent CI".
`src/agent_runner/ci/setup.py`, command `agent-ci --config <file> setup`:

1. **Create** in the organisation of the first repository through GitHub's app-manifest flow, in a session of the
   platform browser ([ADR-085](../adr/085-browser-as-platform-operation.md)) of the repository's fixed task, driven
   by the controller over the runner's socket (op `browser`, only navigate, evaluate, click, snapshot, wait; only for
   the open main session of a task that the workgroup's verified `settings.workgroup` names in `fixed_tasks` and that
   the device runs, else `owner_not_fixed` - [ADR-670](../adr/670-fixed-task-in-the-workgroup-settings.md)): open
   `organizations/<org>/settings/apps/new`, post the manifest with a random `state`, confirm "Create GitHub App".
   Manifest: name "DFX Agent" (or `--name`, §18.4), webhook off, no events, `public` only when several organisations install it, and only
   the permission `organization_self_hosted_runners: write` – the right to register runners of the organisation,
   which is what an organisation scale set needs.
2. **Convert**: GitHub redirects with a one-time code.
   The controller reads it from the browser's answer over the
   local socket, checks `state` and exchanges it itself (`POST /app-manifests/{code}/conversions`, no credential).
   The private key goes from GitHub straight into the key file of the controller's account (0600, atomic); it is never
   in a VM, at the hub, in a chat or a log.
   Client secret and webhook secret are dropped.
   The browser record (row and
   `browser.action` event) masks `code` and `state` of every URL (`workvm.browser.redact_url`); the code is used up
   within seconds.
3. **Install** in every organisation of the configuration (from the stage 0 inventory):
   `apps/<slug>/installations/new/permissions?target_id=<organisation ID>`, "Install".
   The installation IDs are read
   with the app's JWT (`GET /app/installations`).
4. The controller's configuration gets the client ID and the installation IDs; `agent-ci` serves only then.

**Where GitHub wants a person** – signing in as an owner of the organisation, two-factor, passkey, device
verification, "Confirm access" – the flow stops (`ci.setup person_needed step=<step> reason=<sign_in|confirm>`), the
owner takes the browser over per remote control (VNC, PR #276) and completes the step there; the flow looks every 10 s and
goes on by itself once the page no longer needs a person (at most 30 min, then `person_timeout`).
The flow never types
anything into a page and holds no credential of the owner.
A person who is not an owner of the organisation ends the
setup (`not_an_owner`).

**By the operator** (ordered 2026-12-05, for a pool device without the platform browser of the fixed task): the same
three steps as commands of the controller's account, the platform-browser flow above stays (`agent-ci --config <file>
setup` without a step):

1. `setup manifest [--org <org>] [--form <file>] [--name <app name>]` keeps a new random `state` with its time and
   organisation in the private file `<config>.setup.json` (0600) and prints the manifest JSON, the URL of GitHub's
   form (`https://github.com/organizations/<org>/settings/apps/new?state=<state>`) and the state; `--form` also writes
   an HTML page that posts the manifest there.
   The operator opens it in a browser signed in as an owner of the
   organisation and confirms "Create GitHub App".
   When GitHub first asks the owner to "Confirm access" (sudo mode),
   the posted manifest is lost; after confirming, the owner opens the page again (the state stays valid for the
   hour).
   `--name` names the app (default "DFX Agent", §18.4).
2. `setup convert` reads GitHub's redirect URL (or its query `code=...&state=...`, or `<code> <state>`) from standard
   input, takes it only with the stored state of the last hour (`state_missing`, `state_expired`, `state_mismatch`),
   exchanges the code itself (`POST /app-manifests/{code}/conversions`), writes the private key straight into the key
   file (0600, atomic; never printed or logged), stores app ID, slug and client ID in the configuration, drops the
   state file and prints the installation URL of every organisation
   (`https://github.com/apps/<slug>/installations/new/permissions?target_id=<organisation ID>`).
3. `setup finish` reads the installations with the app's JWT and writes each repository's installation ID; an
   organisation without the app is named (`ci.setup not_installed org=<org>`), and the command runs again once it is
   installed.

Tests: `tests/platform/runner/ci/test_setup.py` against doubles of GitHub's pages (`agent_doubles.ci.web`: sign-in,
manifest form, "Confirm access", redirect, installation) and API (`agent_doubles.ci.github`: conversion, organisations,
installations), for both ways.
The live run follows after the merge of #276 and this stage; until #276 is merged the owner opens the
remote control of the fixed task's browser session.

## 18. Re-alignment after the decision of 2026-11-30: CI entirely on agent.dfx.swiss

„Actions müssen vollständig über agent laufen, zwingend! kein Github!!!“ (§13).
GitHub keeps the code and the pull
requests; no workflow runs there.
The platform checks, reports and deploys itself.

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §2 (rule [E-62](../KONZEPT.md#e-62), step P4): the
> private key of the GitHub App "DFX Agent", the installation tokens and every GitHub call of this section (open pull
> requests, definitions, head tarballs, statuses, release pull requests) move to the central executor; the controller
> on the pool device runs the CI VMs with the jobs, definitions and archives it receives as data and reports the
> results back.
> The key file `app.pem` leaves the pool device with the strip (P6).
> This section and §17 describe the
> state built today.

### 18.1 Flow (built in R2)
Two processes on a pool device as in §17.1 (D-3 (b)): the controller `agent-ci` under its own account and the CI area
of `agent-runner` behind the local socket.
No GitHub Actions, no GitHub runner, no webhook, nothing under
`.github/workflows/` is read or written.

1. **Trigger** (`src/agent_runner/ci/controller.py`, `poll`).
   Every `poll_seconds` (15–3600, default 60) the controller
   lists the open pull requests of each configured repository through the app: one GraphQL query per hundred
   (`query CiOpenPulls`, on the `graphql` budget, ADR-1052 section 5), with REST's pages (`GET /repos/{repo}/pulls`)
   as the fallback when the query cannot answer or the `graphql` budget is used up (ADR-1052 section 6).
   A pull
   request that is no longer open ends the checks of its head (`closed`); a new head SHA ends the checks of the old
   head (`superseded`, their statuses become `error` "superseded by a newer head").
   That the controller learns of a new head, a closed pull request and an ordered start by the timer of this poll and not by the event is a defect against [E-105](../KONZEPT.md#e-105).
2. **Attribution** (`attribution.py`, D-12): a new head counts only when a session of the platform created its pull
   request (`github.create_pull_request` succeeded and opened it, not `existing`, as in §17.3: the runner's own
   `runner.operation`, else the link the creating device registered at the hub, read and opened with the workgroup
   key, §18.6).
   Every other
   pull request is not checked, gets no status and is audited when it is refused (`ci.job` `refused` under the
   repository's fixed task, reason `pull_request_not_from_agent` or `repository_not_served`).
   Before that the
   repository's **release rules** apply (§18.2): a pull request from the repository's own branch with exactly a rule's
   head and base branch is served whoever opened it and attributed to the fixed task (`ci.job` `accepted` with basis
   `repository_task` and reason `release_rule`).
3. **Definition** (`definition.py`): `.agent/ci.json` on the base branch of the pull request, read through the app
   (contents API).
   The checks and their commands are those the base defines; they run on the head's code (step 4).
   A
   change of the file in a pull request takes effect after its merge.
   The file is read again on every poll for each
   followed head (conditional requests); when the base changed it, the head's unfinished checks end (`superseded`,
   status `error` "superseded by a changed .agent/ci.json on the base") and the head is checked again with the new
   definition.
   Statuses an earlier definition left on the head stay until its next head; the merge gate does not
   count them (step 7):

   ```json
   {"checks": [{"name": "unit", "command": "pip install -e . && pytest", "cpus": 4,
                "timeout_seconds": 3600, "cwd": "."}]}
   ```

   At most 20 checks; `name` `[a-z0-9][a-z0-9_-]{0,39}`, not `ci` (reserved for the aggregate `agent/ci`, step 6;
   status context `agent/<name>`), `command` up to 4096
   characters, `cpus` the CPU cores of the check's VM, one of the sizes of the package catalogue, which gives its RAM and disk (§7.2; required, no
   default, neither in the file nor in the controller's configuration), `timeout_seconds` 60–5280 (default 3600),
   `cwd` a relative path without `..`.
   5280 is the work time of the check's VM (13-work-vm.md §12.2b, ADR-1849).
   A value from 5281 to 21600, the maximum before that limit, is read as 5280, and the controller logs `ci.definition_deprecated` for it.
   The file is read on the base branch, so refusing such a value would also stop the pull request that corrects it.
   A value above 21600 makes the file invalid, and the status `error` on `agent/ci` names the pointer and the limit (`timeout_seconds above 5280, the work time of a CI VM (ADR-1849)`).
   A rule that becomes stricter keeps reading what was valid before it, for the same reason.
   While the switch `run_vm_lifetime` is on, `timeout_seconds` is cut to what is left of the lifetime of the check's VM
   after its start, transfer and setup, and a check that limit ended is `timed_out` with the reason `lifetime`.
   A check without `cpus`, with a size the catalogue does not have or with the former key `size` makes the file invalid with the
   code `vm_size_invalid`: the status `error` on `agent/ci` names the pointer, the code and the short reason (a status
   keeps 140 characters), the controller's log the pointer and the code.
   JSON, not YAML: the runner has no YAML parser and needs none.
   Without the
   file nothing runs and no status is written; a file that does not fit gets the status `error` on `agent/ci` with the
   JSON pointer of the first problem, behind the digest of that file (step 6).
4. **Archive.**
   The controller fetches the head's tarball through the app (`GET /repos/{repo}/tarball/{sha}`, one
   redirect to codeload without the token) into its spool (`spool` of the configuration, group-readable by the
   runner's account, mode 0640) and deletes it when every check of the head has ended; archives left by a restart go
   after 6 h.
   4a.
   **CI start rule** ([ADR-889](../adr/889-one-ci-start-rule.md), owner decision of 2026-12-10).
   Every check of
   `.agent/ci.json` has `kind` `light` or `heavy` (default `heavy`).
   A pull request that is a draft without the label
   `ci` (compared without case) is not attributed and gets no archive, status or VM.
   Where the review records decide, a Review 1 record of its head without a merge blocker takes the place of the label, but not for a release rule's head (ADR-889 section 2 point 2).
   A head's light checks are queued
   while its pull request is not a draft or carries the label `ci` (also a release rule's head) and start only once the
   head's Review 1 comment exists (step 5, ADR-902; a release rule's head is not held); setting the label, or
   marking a draft ready whose head never ran them, queues them on the next poll - once per head: leaving draft never
   starts again or restarts a light check the head already ran under `ci` (ADR-889, so a Ready of the guard changes
   nothing) -, and a queued light check of a pull request that became an
   unlabelled draft again waits ("waiting for the label ci or ready for review"); a running one that no command ordered
   is stopped in the runner (`cancel`, reason `stopped`, log line `ci.check_paused`, audited `ended` `cancelled`),
   waits the same way and later starts under the key `.../<name>#<n>` (the `n`-th stop), so the runner never joins the
   stopped check - also after a restart of the controller: the ledger keeps the head with the count while the draft
   waits, without attributing it, until the label, ready for review or a command attributes the head again.
   A light check a command names runs also on an unlabelled draft, also one that already waits there.
   A **heavy check never runs in the CI** ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md), the owner's decision of 2026-12-30): `Controller._accept` leaves it out of the head's checks, so no release rule, command, start of the hub, rerun or retry reaches it, and `Controller._end_heavy` ends what an earlier controller left of one (`error` "stopped: heavy checks never run in the CI").
   A light check is also started by the **manual
   platform command**: a comment `/agent-ci run <40-hex head sha> <check> ...` on the pull request by a person's
   account (`user.type` `User`) with write access (GitHub's collaborator permission `admin`, `maintain` or `write`), given by a
   person or on a person's explicit order.
   A check that a restart of the runner cut (`runner_restarted`) runs again by itself, on the same head, each time (`uncounted` of `ci_retry`).
   The controller reads the newest 100 comments of the repository once per poll
   (`AppGitHub.orders`, Metadata read for the permission); the command queues the named light checks (without names it is dropped,
   `ci.order_dropped reason=no_heavy_checks`) for exactly that head of an open pull request; a command for another head starts nothing while that
   head is not the current one, and applies once it is (it is read again every poll); a check already run on the head
   is not started twice, except one whose status is `error` (a fault of the platform, or a run that ended `cancelled`):
   a new command that names it
   replaces that run (`controller.Controller._order_again`; never after `success` or `failure`, also after a restart;
   a member's rerun runs a check it names again whatever its end, always under a new key,
   ADR-889 addendum of 2026-12-29), and the hub's retry
   schedule (`ci_retry` of the device state, contracts/changes/CI-RETRY.md) runs a check of that kind again by
   itself when it lists the reason (`controller.Controller._again`: `pending` "retry 2/3 after vm_lost", the wait and
   the bound the hub's).
   A replay never starts a check again; only a new comment
   does: the controller's ledger (`open-heads.json`) keeps every handled command (comment ID, head and names) as long
   as the read of the newest 100 comments returns it, and every command not applied yet, and a restarted controller
   skips the comments it names; a ledger without handled commands (written before #895) makes the first successful and
   complete read after the deploy mark the commands it returns handled without applying them; a read with a comment it cannot judge
   (`ci.order_unjudged`) applies its other commands but forgets nothing and, while the repository is still seeding,
   applies nothing and ends no seeding.
   An ordered check queued or running at the restart comes back from the ledger's heads
   (`Controller._resume`), also on an unlabelled draft, which is followed again for exactly that.
   A newer head of the pull request ends every check of the older head in the
   same poll (`superseded`, step 6).
   A start an admin gave past the review rule (`past_review` of `GET /v1/device/ci-starts`, [ADR-4463](../adr/4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md)) lifts step 5's hold for exactly the checks it orders, at its head and for the workgroup that bears the head's run, once the hub confirmed it.
   A release starts one check under one key, once, and never moves; `controller.Exemption` states the rule and its three places.
   A release that was not spent lives only in the memory of the controller (`controller.Controller.past_review`), with its head, its workgroup and the version of the definition it was given for.
   The ledger names its checks as ended, so a restart ends it: the check waits, its status says why, and an admin starts it again (`Controller.cut`).
   Before the start of that run goes to the runner the ledger, its file and its directory on the disk, says that the release is spent on its key (`Controller._spend`); while the ledger cannot be written the check waits (`ledger`) and nothing starts.
   While the runner's answer is missing the controller asks for the check under that key alone (op `joined`), also after a restart, and never sends `check` for it again; the answer ends the release.
   Where the runner knows none, it closes the key and the release is lost (`ci.release_lost`): the check ends `error` `runner_restarted`.
   A head that left and came back may use the closed key again; the runner refuses it (`key_closed`), and the check takes the next one (`Controller._reopen`).
   Every new key of the check has none: the hub's own retry, a rerun and any later start need Review 1 or a new start of an admin; another head, another definition, another bearing workgroup and the end of the pull request drop the whole release.
   A start past the review rule is live only in the memory of the controller that read it (`controller.StartIntent`); the ledger holds it as revoked from the first note on.
   `Controller._revoke` alone revokes one: its pull request closed or got another head, the definition changed while the hub's answer was missing, or the hub refused its `taken`.
   A revoked start releases nothing any more and is ended `pull_request_left` at the hub, also by a restarted controller.
   It stays noted while the hub lists it or its list cannot be read, and for two hours after it was noted (`BYPASS_KEEP_S`, the monotonic clock).
   One list of the open pull requests without the start's head revokes it, whether or not a poll saw that head before.
   A start older than what this controller itself saw of the head without a break is revoked too (`controller.Controller._stands`).
   Its age is the one the hub says (`age_ms`), counted back by the monotonic clock from the moment the controller asked (`controller._given`); no wall clock of the device counts, and a start without an age is revoked.
   The hub counts it by a clock nobody sets back, in the process that took the start, as well as by its wall clock and says the larger one, so a wall clock set back alone makes no start younger; a hub that started again since, or whose wall clock is behind the start, says none.
   A start that names its workgroup - a rerun, one past the review rule and every start of a pull request outside the core repositories (list `poll_only`) - waits while no workgroup bears the run yet.
   One of another workgroup is refused `other_workgroup`, and one of a pull request no session created `not_from_session`.
   No start of the lists `past_review` and `poll_only` causes a read of a fact at GitHub ([E-93](../KONZEPT.md#e-93)): its head is not followed for it.
   While the poll does not follow the head by itself the start stays open, and the hub shows `head_not_synced` (`Controller._start_lacks`).
   On a followed head its check causes the fetch of the archive that every queued check causes, and no other (the table of every call is in ADR-4463).
   A restarted controller follows no draft for the retry decision of a check only such starts ordered: it decides from the ledger, and the check ends with its own error (`Controller._judge_left`).
   That end reads nothing at GitHub in any setting of `reports`; with `check_runs` it waits in the ledger while the hub's record cannot tell yet what became of a check run asked for (step 6).
   It is posted on a name only where the ledger proves that no other pull request has anything for that name on the commit (`parties`, `Controller._sole`); elsewhere the decision ends without a report.
   The decision of an ordinary check keeps its last word whoever else reported there (step 6).
   The ledger keeps for each ordered check the workgroup it was ordered for (`Controller.bearers`), and that check alone waits (`owner`) while the head is attributed to another.
   Such a check looks for no room and asks GitHub for no download link, and one that a release alone lets start gets the link only after the release was spent (`Controller._start`).
   A start of a repository the configuration does not name is reported `repository_not_served` once (`Controller._unserved`) and stays open for another controller.
5. **Run** (`area.py`, op `check`).
   A task in the working mode `coordinator` is no exception to the hold that follows ([ADR-1478](../adr/1478-coordinator-light-checks-on-push.md) as amended on 2026-12-24).
   A check starts only once the defect-free Review 1 comment of its head exists ([ADR-902](../adr/902-no-ci-before-review-1.md), "No CI before Review 1": the label `ci` does not lift that, a new head needs its own comment, or a Review 1 record the hub carried over to it (`docs/a38.md`, section "Review records"); a release rule's head is not held;
   this replaces "a light check needs none" of ADR-889 and the queuing of step 4a only decides which checks wait) ([E-59](../KONZEPT.md#e-59), [ADR-655](../adr/655-full-suite-after-review-1.md);
   target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a, rule [E-62](../KONZEPT.md#e-62), last steps of P7: the central executor, which runs `github.comment` from P4, gives the controller the `review` answer): the controller asks the runner's `review` (repository, head SHA;
   a succeeded `github.comment` of this device whose result names the first run on that head and whose machine block names exactly that head) once per tick while a check of the head is queued and the answer was no, and then, at most once per `poll_seconds`, the pull request's comments at GitHub: a comment counts only when its author's numeric user ID is the pull request author's,
   its machine block is well-formed, names exactly the head and reports 0 defects, and the A38 guard's own check counts it as the first run on that head (§18.6); until then the status is `pending` "waiting for the defect-free Review 1 comment of this head" and `agent_ci_checks_held_total` counts the ticks.
   The head of a release rule's pull request (§18.2) is not held: its commits were each reviewed in their own pull request.
   It then starts only while a CI VM of its size would start now (`capacity`, the device's admission, kind `ci`, §6.6); otherwise it waits in the controller.
   It starts on the first tick on which `capacity` answers `fits`.
   A check that may start but does not is never a silent "queued": its status and the aggregate `agent/ci` name why and since when (`Controller._wait`), for example `queued: no room for a 4-core CI VM on this device (memory) since 11:50 UTC`.
   The reasons are a closed list (`controller.WAITS`): `room`, `runner`, `github`, `owner`, `behind` and `ledger`.
   `room` names what `capacity` named against the VM (§17.4).
   `runner` names `runner did not answer capacity in time`, `runner not reachable` or `runner refused capacity (<code>)`, and for the start itself `runner did not answer check in time` or `runner not reachable`.
   `github` names a head without its archive, with `waiting for GitHub (quota)` for GitHub's rate limit.
   `behind` means that a check of an earlier pull request waits for room first; when that check waits for the runner's answer to `capacity` instead, the later heads' checks name the same runner reason under `runner`.
   Another reason replaces the shown one only after `poll_seconds`, and an unchanged text is not posted again, so a waiting check costs GitHub one status per change; `agent_ci_checks_waiting_by_reason{reason}` counts the waiting checks by reason.
   Every call of the runner over the link is answered within 5 s (`RUNNER_ANSWER_S`), `capacity`, `check` and `pull` within 30 s (`RUNNER_SLOW_ANSWER_S`); a call without an answer counts as a runner that does not answer (`LinkTimeout`, `ci.link_timeout`, `agent_ci_link_failures_total{op}`) and is made again on a later tick, so one runner operation that hangs never holds the other heads.
   That holds as well for a pull request the controller does not follow yet: while its `review` or `pull` got no answer, every tick takes it again (`Controller.missed`), at most 16 of them.
   The tick asks `review` for all of them at once and ends its round at the first `pull` without an answer, which waits 5 s there as well, or after 10 s (`TICK_S`).
   An answer of `review` or `pull` that came after the controller stopped waiting is kept for 30 s and given to the next identical question (`src/agent_runner/ci/beside.py`), but only a clean Review 1 record or an owner: any other answer may be over by then and is read anew.
   One of `starts`, which only a poll asks, is kept for 900 s, longer than a poll that waits for the runner at many pull requests; every `start_end` drops the lists read before it, so no start is taken twice, and the age of a start past the review rule grows with the wait.
   When `capacity` answers `elsewhere`, the controller names the head's short-lived download link with the `check` (§18.1a), and the check runs on the device the hub placed it on; the hub stores no copy of code, and no head archive passes it (ADR-631, addendum of 2026-12-12, section 8 withdrawn; ML-20).
   The area then obtains a fresh work VM of scope `ci` whose row names the pull request's task and creating session (D-13), unpacks the head archive into `/workspace` (`sudo -n /bin/sh -c 'tar -xz --strip-components=1 …'`),
   runs the command as a job of the VM's job helper (`bash -lc` as root in `/workspace/<cwd>`) and follows it like a test run ([ADR-080](../adr/080-test-runs-as-operations.md)): time limit on the host clock (`timed_out`; while the switch `run_vm_lifetime` is on also the lifetime of its VM from its allocation, reason `lifetime`, 13-work-vm.md §12.2b),
   credit of the organization (`cancelled`, `credit_exhausted`), cancellation by the controller (`superseded`, `closed`), a VM that stops answering (`error`, `vm_lost`).
   As for a test run (HOT-45), a poll without an answer does not end the check: the area asks again every poll, reports the silence to the work VMs (their alarm `workvm_unresponsive` after two minutes) and ends the check `vm_lost` only after 15 minutes without any answer (log line `runner.ci unresponsive`), at once when the VM no longer knows the job or its row is no longer `running`.
   Always: the counts of the summary line are read (`testrun.summarize`), the log reference is taken (`{bytes, kept: "nowhere"}`: the complete output goes with the VM, the hub stores no full log, ADR-080 addendum of 2026-12-12) and the VM is deleted (`ci_ended`).
   A check that ended `failed`, `timed_out` or `error` keeps its failure tail before the VM goes: the last 8 KiB of the output, secrets masked (`agent_runner.ci.tail`), for its final `ci.check` event only (ADR-080, clarification of 2026-12-16).
   Since [ADR-817](../adr/817-ci-never-queues-for-hours.md) the controller names the head with every `check` (repository, pull request number, head SHA, base branch) and the runner gives the command these, checked, as `AGENT_CI_REPOSITORY`, `AGENT_CI_PULL_REQUEST`, `AGENT_CI_HEAD_SHA` and `AGENT_CI_BASE_REF` - names and numbers,
   no credential - so a command can fetch the history the archive leaves out; and when room is short the controller starts the checks of release pull requests first, then those of a repair of the target branch (title "Unblocks develop" or label `unblocks-develop`), then the rest, each rank in the order the controller accepted the heads (ADR-889;
   before, the order the Review 1 comments were found); once a check finds no room, no check of a later head starts in that tick (no smaller check overtakes a larger one).
   A check of the hub's own queue also finds the merge base of its head unpacked (section 18.1c).
   A second `check` with the same key (repository, pull request, head, digest of the definition, name) joins the first: a restarted controller does not start a check twice, and a changed definition never joins an earlier check.
   A check the controller cancelled as `superseded` is not joined: when its head or the base's definition comes back, it runs anew.
   A restart of the runner ends no check (D-14, [ADR-1929, amendment](../adr/1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md)): the next runner takes each up under its `check_id` before it serves the controller.
   A running one goes on in its VM, with its time limit and the life of its VM counted over the restart; one of which nothing ran starts; one that ended keeps its result; one on another device is followed at the hub again.
   What this needs lies sealed with the task's key in `<runner home>/run-files` (kind `check`) until the check is forgotten.
   A check whose VM or job is gone, whose VM never answered the next runner, or whose record could not be kept, ends `error` (`runner_restarted`); one its controller had cancelled ends `cancelled` instead.
   The hub's schedule runs a light check that ended `runner_restarted` again with a status that says so, never silently, and counts no run for it (step 4); no heavy check runs here ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)).
   A check handed to the hub whose placement was not kept has its ticket settled at the hub (section 18.1a step 2): it starts here only when no device claimed it, and a claimed one is followed.
   Of several kept records that name the same run, VM or placement, of whatever queue, only one is taken up; the others are forgotten.
6. **Report.**
   Per check a commit status at the head SHA: `pending` "queued" (or "waiting for the defect-free Review 1
   comment of this head" while step 5 holds it), `pending` "running", then `success`
   (passed), `failure` (failed, timed out) or `error` (cancelled, error) with state, duration and counts (e.g. "passed in
   2m05s: 3 passed, 0 failed") and the link of the head's page ("The page of a head" below).
   Each description - per
   check, the aggregate below and the `error` of an invalid file - starts with the digest of the definition it belongs
   to (`[<12 hex>] `, `definition.stamped`, the first 12 hex digits of the SHA-256 of the base's file).
   No line of the
   output goes to GitHub.
   A status GitHub did not take is posted again on the next tick (10 s).
   **One status per head** (owner decision of 2026-12-06, `aggregate.py`): towards GitHub the checks of a head are
   one status on `agent/ci` - `pending` while a check is held for Review 1 ("waiting for the defect-free Review 1
   comment of this head"), queued or running ("1 of 3 running, 1 queued, 1 passed"); `failure` (a check `failed` or
   `timed_out`) or `error` (else) as soon as one check ended other than `passed`, naming those checks, also while
   others still run; `pending` "N light not started" while a light check of the definition has no run on the head
   (`Head.unstarted`: a draft without the label `ci` on which a command ran only some of them, until the next poll
   after it becomes ready), even when every check that ran passed; `success` only when the head has checks, every
   one that ran `passed` and every light check of the definition has a run that passed (fail-closed: a state the
   aggregate does not know counts as not passed); `error` "superseded by a newer head" when a new head supersedes it
   while a check was open, or when its checks had all ended but a light check never ran (its aggregate was still
   `pending`); any other superseded head whose checks had all ended gets its final aggregate when GitHub had not taken
   it yet, so a `failure` or `error` of its ended checks stays its last word.
   The own status of a check follows the same rule: `error` for an open check, the final status GitHub had not taken
   for an ended one.
   Each last word of a superseded head is posted again every tick until GitHub takes it (dropped when
   a followed head posts a new status on the same commit and context, when GitHub refuses it for good - `not_found`,
   `unprocessable`, `gone` -, after 1 h, the oldest beyond 200 waiting, and all of them when the controller restarts,
   which keeps them in memory only), so it does not stay `pending`.
   A `success` that waits is not dropped for an older status of another pull request: it waits on.
   It is no last word where the check ended in a newer `failure` or `error` for whichever pull request on the commit, also
   when GitHub refused that status and it gave way since: an `error` with the reason why the head was superseded is posted
   instead, or nothing while a `failure` GitHub took is the newest status there or the newer result waits as well.
   Where the same pull request is followed again on the same commit after a restart with a changed definition and reports
   that context itself, its earlier turn posts no last word there: the newer status stays.
   Where another pull request reports that context on the same commit, a last word gives way to it: the other one's
   status is posted again.
   A context an earlier controller left of a heavy check is no exception: none runs in the CI, and the merge gate counts
   none ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)).
   Once GitHub took a `failure` of a check, no older `success` is posted there once more or as a last word, also when a
   `pending` or an `error` followed it; only a followed pull request whose `success` GitHub had refused still posts it.
   Where such a `success` would be a last word and a `pending` or an `error` followed that `failure`, an `error` with the
   reason why the head was superseded is posted instead.
   The link of a last word is the head's page, as for
   every status of a check.
   A check may not be named `ci` (`definition.RESERVED`).
   The
   repository's setting `statuses` of the controller's configuration (`repos.py`) chooses `checks` (per check only),
   `both` (default: the aggregate and per check, so a branch rule that requires `agent/<name>` keeps working) or
   `aggregate` (`agent/ci` alone); the
   runbook ci-controller.md §9 names the switch.
   **As check runs** ([ADR-4550](../adr/4550-the-ci-controllers-checks-show-as-running.md)): the setting `reports` chooses `statuses` (default), `check_runs` (the target) or `both`, and everything above holds for check runs with the same texts.
   A check that waits is `queued`, one that runs `in_progress`, one that ended `completed` with `success`, `failure` or, for every `error`, `cancelled`.
   Each phase that begins is a new check run, created in that phase, and the run before it is ended as `cancelled`; a new text or the end updates the run.
   `agent/ci` stays `in_progress` between two checks of a head.
   `<spool>/check-runs.json` (mode 0600) keeps over a restart which runs are the controller's.
   After a creation without an answer the controller asks the hub (`POST /v1/device/github-mirror/{owner}/{name}/ci-reports`), never GitHub, and does what the hub decides: it takes up the run the hub names, waits, or sends the creation once more.
   It has no time limit and no rule of its own for this, so without a decision it creates nothing and asks again.
   That holds for a later state of the check as well: it goes out only when the hub lets the open creation be sent once more.
   Where the hub does not decide for the device, or GitHub refuses check runs (`403`, `ci.check_run_forbidden`), the hub answers `status`: the report goes out as a commit status (`ci.check_run_as_status`), and the unfinished check run of the name gets the same report.
   Without that answer the controller changes the form of no report, and after a `403` it writes no check run of that name on the commit, also after a restart; it asks the hub again.
   Where the last report of a name waited for that answer and went out as a commit status meanwhile (`both`, `statuses`), the first poll after the answer writes its check run, once.
   A report the hub answered with `status` stays a status until the next report.
   While `check-runs.json` cannot be written no check run is created, since a restart would make it a second time; what changes or ends a check run that stands goes out.
   The file holds at most 10,000 names: a new one takes the place of the oldest with nothing open, and never of one that waits for the hub, such as a refused one.
   Where every name has something open, the new one gets no check run until there is room (`ci.check_runs_full`), and its report is made again.
   The file also names each followed commit whose unfinished check runs the hub has not named completely yet (`unread`), and every poll asks for those again, also when no name of the commit is in the file any more.
   A check the definition no longer names ends as `neutral`.
   After every poll the controller ends each unfinished run that no followed head and no last word reports, with "no result: this head is no longer checked".
   Where a status of the app stands on the commit already, from before the change of the setting, it is kept up to date beside the check run until the next push.
7. **Merge gate** (`github/merge.py`, `ci/tasks.py`): per repository in `<HOME>/ci/area.json`, key `merge_gate` (list
   of repositories, default empty).
   The app's account is no setting: the controller reads the app's slug at GitHub
   once (`GET /app` with the app's JWT) and names it to the runner on every tick (op `app` of the CI area), which
   keeps `<slug>[bot]` in memory only (`Area.app_login`).
   For a gated repository
   `github.merge` needs the checks of `head_sha` `success` - leaving out every context whose newest status the app's
   account created under the digest of an earlier definition (`merge.earlier_of`), so a check the base no longer
   defines or an `agent/ci` error of a file the base has fixed blocks no merge, also not through the workgroup's
   criterion `checks_green`, which then reads the same state - and, for every light check that `.agent/ci.json` on the
   base branch of the pull request defines (read at the merge, `merge.required_checks`; ADR-4552: a status of a heavy
   check is neither required nor counted, whatever it says, and a base whose checks are all heavy requires
   no status of agent CI), the newest status on
   `agent/<name>` that the app's account `<slug>[bot]` created `success` under the digest of that file (step 6;
   `merge.green_of`, from `GET /repos/{repo}/commits/{sha}/statuses`, which names each status's creator).
   A status
   another account posts never counts, also when it is newer, and
   neither does a `success` of an earlier definition the controller has not checked again yet, nor one of the app
   without a digest.
   The aggregate `agent/ci` that the app's account created `success` under that digest stands for
   every required check (it is `success` only when every check that ran passed and every light check of that
   definition has a run that passed, `controller.Head.summary`), so a repository whose setting
   `statuses` is `aggregate` passes the gate as well; it never hides a red status, since the state of the
   head's checks above counts the newest status of every other context.
   Since WP-29a (RG-04) and ADR-1905 every merge is written by the hub's merge executor, which no device's
   `merge_gate` reaches: the gate of every merge the executor writes is decided by the hub's declaration
   `agent_hub.automerge.hubfacts.MERGE_GATE` (repository and the account whose statuses count; empty by default, like
   `merge_gate`).
   For a declared repository the hub's facts build runs the same gate (`agent_hub.automerge.rules.gate`), a head it
   holds has `checks` `failure` in the kept facts, and the executor's assessment refuses it on every path; a device's
   `merge_gate` gates only its own pre-check of `github.merge` (ADR-1905).
   It holds no merge a person makes through their own GitHub account ([ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)).
   `github.get_checks` keeps GitHub's combined state (its contract is unchanged), so a status an
   earlier definition left on the head shows there until the next head; the gate's refusal names the state the gate
   read.
   A base without a
   valid definition, or a runner whose CI area the controller has named no app to yet (also right after a restart of
   the runner, until the next tick), is a refusal.
   Otherwise `rights_denied`, whatever the workgroup's
   criteria say; GitHub's required checks are not available on
   the Free plan for private repositories (D-9), so the gate is the platform's. **The gate stays off until R3 holds**;
   until then it holds no merge.
   Which reviews a merge needs is in `docs/a38.md`, "Which reviews Ready and a merge need", alone.
8. **Migration numbers** (`migrations.py`, HOT-54, [ADR-386](../adr/386-migration-numbers-of-parallel-pull-requests.md)
   §2): every open pull request of a base that declares `.agent/migrations.json` - also one refused in step 2, since
   this reads names and runs nothing - gets the status `agent/migrations` on its head: `failure` "not mergeable: …"
   with the number to take when a migration number is taken on the base, doubled, leaves a gap or when a migration of
   the base is changed; else `success` with the numbers and the other open pull requests that take the same number, or
   "no migration".
   The base's declaration and directories are read on every poll (conditional requests), a pull
   request's files once per head; a status is posted only when it changes.
   A read that fails is
   `agent_ci_github_errors_total{call="migrations_<read>"}` and waits for the next poll.
   A series that the base's `.agent/migration-ids.json` names takes IDs
   ([ADR-504](../adr/504-migration-ids-instead-of-numbers.md) §6): its findings are `changed`, `name`, `duplicate`
   (an ID twice across the ID series, or an ID a pull request with a lower number adds too - the tie-break of §1) and
   `requires` (a `-- requires:` header line on no older stem of the series); the status names a suggested ID and, as
   information, a late ID.
   The `-- requires:` lines are read from the blobs of the new ID files, once per head.
   On a
   base with an ID series, a pull request that cannot be read holds the status of every pull request of that base that
   adds an ID for that poll.
   A pull request that renames migrations next to a duplicate on the base is a repair
   (ADR-504 §7): `released.txt` of that series is read once per poll and base, and each rename of the series is judged
   in this order - while the series would not end unique and gapless, `changed` with "the series is not unique and
   gapless after it"; a file `released.txt` lists or one before the duplicate, `changed` with "changes <file>, already
   on <base>" (the refusal of `github.merge`, `github.migration_note`, adds the undo text); while the
   file lists no release above its seed, `changed` with "the review decides which files are unreleased"; then a rename
   passes when its bytes stay (an ID file may change only its `-- requires:` lines), an edited one stays `changed`.

Billing, audit and monitoring as in §17.6 with these changes: the audit target is an opaque keyed ID, `ci:<24 hex>`
for a head and `ci:<24 hex>:<8 hex>` for one of its checks (HMAC-SHA-256 of repository, pull request number, head SHA
and check name under a random key the controller keeps in memory and draws anew at each start; `controller.target_of`).
The hub sees no pull request number, commit or check name ([04-crypto.md §7](04-crypto.md#7-what-the-hub-sees-in-plaintext-exhaustive)):
the runner's CI area and the hub's outbox refuse any other `ci.job` target, and only the controller's own log lines
`ci.audit` and `ci.audit_failed` (a call that failed; the runner may still have taken its row when the connection
broke after it) tie a target to its pull request number on the device (the lines name no repository, as every log
line of the controller: where one controller serves several repositories, the number alone does not name the pull
request).
Within one start of the controller a head and each of its checks keep their targets, so every row the controller
writes for them carries the same target, however often it is written.
A restart of the controller draws a new key:
the rows it writes for a head after the restart carry other targets than its rows before it, and nothing at the hub
ties the two (the rows share the task; only the `ci.audit` and `ci.audit_failed` lines of the device's log tie both
targets to the pull request number).
A row the runner does not take because it is away or does not answer in time is kept by the controller and sent again on every tick until the runner takes it (`Controller.unsent`, the log line `ci.audit ... again=1`; at most 1,000 rows, in memory only); a row the runner refuses is refused for good.
Each call that timed out may have been taken, so the hub may get such a row once per call that timed out.
Rows the hub stored before this form keep their former targets: the audit chain
is append-only and nothing rewrites them.
Roll-out of this form: first `agent-ci` on every device that runs it,
updated with `install --source <release commit> --start` (a restart keeps its program environment and with it the old
controller), before the hub and at the latest together with that device's runner; then the hub; then the runners (the
hub before
the runners, as for every contract change, §18.6).
An older runner and an older hub take the opaque form (their
former pattern covers it); a newer runner and a newer hub refuse the rows of an older controller, which are then lost
(`contracts/changes/CI-01.md`).
Stages `accepted` (a head whose checks run),
`refused`, `ended` (one per check, result the check's state); metrics `agent_ci_heads_accepted_total`,
`agent_ci_heads_refused_total{reason}`, `agent_ci_definitions_invalid_total`, `agent_ci_checks_deferred_total`,
`agent_ci_checks_held_total`, `agent_ci_checks_ended_total{state}`, `agent_ci_check_failures_total{stage}`,
`agent_ci_github_errors_total{call}`, `agent_ci_link_failures_total{op}` (runner calls without an answer),
`agent_ci_checks_waiting_by_reason{reason}` (step 5), `agent_ci_release_pulls_total{outcome}` (§18.2), `agent_ci_checks_running`,
`agent_ci_checks_waiting`, `agent_ci_oldest_waiting_seconds`, `agent_ci_oldest_room_wait_seconds` (ADR-817: only checks whose
Review 1 comment was found; a check the hub's retry schedule queued again only from the end of its backoff),
`agent_ci_poll_age_seconds`, pickup and check duration
sums, and `agent_ci_build_info{commit}` (always 1: the commit of this repository the controller runs, from the
`direct_url.json` pip wrote when `install --source <commit>` built its program environment, or `unknown`; the first log
line of every start, `ci.started commit=<sha>`, names it too, so a stale controller on a device is seen).
Labels are
closed codes only, and that one commit SHA.

Tests: `tests/platform/runner/ci/` against the GitHub double `agent_doubles.ci.github` (installation tokens, open pull
requests, contents, tarball with the codeload redirect, commit statuses, check runs, missing permissions, faults), the runner area
with the real PostgreSQL store and the fake Lima and job helper of the work VM tests, and the merge gate through the
operation pipeline (`tests/platform/runner/github/test_merge.py`).

**The page of a head** ([ADR-691](../adr/691-ci-check-page.md)).
GitHub gets states only; the detail of every check is on agent.dfx.swiss.
Each head the controller accepts is a run with an ID of its own (`Head.run`, UUIDv7, new with every acceptance).
Each change of a check's state as the page shows it (`held` while step 5 holds it for Review 1, `queued`, `running`, the final state, `superseded`) goes to the runner's CI area (op `report`), which writes it as the encrypted event `ci.check` of the head's task and session with `ref` = the run, adding what it knows itself (start, end, duration, exit code,
test counts and the log reference).
The web shows the runs on the task's tab **CI**; one run alone is `<task_url>?tab=ci&run=<run>` (`CiConfig.page`), the target of every status of the head's checks (`Controller.target`): the aggregate `agent/ci` and each `agent/<name>`, in every setting of `statuses`.
`CiConfig.link` builds every link from `task_url` and puts the current unique name of the task's organization in place of the configured one (ADR-2813): the area hands it on from `org_names` of the device state with the op `retry` of every tick.
The status of a definition that does not fit links to the task (the head has no checks), and so does every status once the runner answered `report` with `unknown_op` (an older runner, whose page would stay empty), until the controller restarts.
The log of an ended check is only its reference `{bytes, kept: "nowhere"}` (step 5): the hub stores no full log (ADR-080, addendum of 2026-12-12), so the page shows the state, the counts and the size of the output and says that the full log is not kept by the hub; a log stored before (`{object_id, ...}`, under the job ID of the check's command) is still shown; there is no live log.
The final event of a red check also carries `tail`, its masked failure tail of step 5 (ADR-080, clarification of 2026-12-16), which the page shows under the check.
The event carries names, states, closed reasons, times and counts and, of the output, only that tail - never the command or its environment - and the hub takes it only from a device assigned to the workgroup, for a session that runs on it or registered its pull request's link (the binding of the log, §18.6), into a run that device wrote first; devices never pull it.
A session the hub moved off the device since still counts as running there for this kind ([ADR-691](../adr/691-ci-check-page.md), amendment of 2026-12-29).
A device of the task's workgroup reads the task's events for a session's `get_task` with `ci` (`GET /v1/device/tasks/{task}/ci`), and `agent-platform task ci` reads them as the page does.
The readers are the task's readers.
A report that fails changes no check and no status.
A running check is reported once more when its VM is ready (its start); a final report waits while the area still ends the check (`not_ready`: its summary and log reference are not taken yet), and the last reports of a head that ended are asked again for up to 15 minutes.
A restarted controller follows a head again under a new run; the page lists the newest run of a head by the same device and shows an older one as replaced (a run of another device never replaces one).

### 18.1a A check on any device with room (ML-20)

The owner's decision of 2026-12-22 ([E-78](../KONZEPT.md#e-78) point 6, [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) D-2020-14): it must not matter on which device a VM runs.
A check is therefore never bound to its controller's device; behind the switch `ci_check_anywhere`, whose state in each environment `src/agent_hub/features.json` holds.
The switch gates only new placements: the routes `room` and `place` and the placing of the job `ciplace.place`.
Switched off, the job still ends the open rows: every `requested` one `gone` with `unplaced` at once, so its controller's device runs it; a `placed` one whose target is lost `gone` with `lost` instead of being placed anew; a lost `running` one `vm_lost` as before.
And `poll`, `cancel`, `report` and `ci_placements` of a device with open placements stay served, so a placed or running check finishes, is reported and leaves its target's occupancy.
The source's signal is its own: `ci_place` of the device state comes with `ci_placements` and is true only while the switch is on; the CI area asks `room` and hands a check to the hub only while it is true, never on the presence of `ci_placements` alone (step 1).

1. **Room**: When the controller's device has no room for the check's VM (`capacity` of step 5 names a reason), the controller asks `capacity` again with the head's owner; while the device state names `ci_place` true, the CI area asks the hub (`POST /v1/device/ci-placements/room`) whether an eligible device of the owner's workgroup has room and answers `elsewhere` when one has.
   When none has, the hub keeps for 60 seconds that the check waits (`hub.ci_wait`), and the controller asks again on its next round; meanwhile the measuring VMs beyond the guaranteed share of ADR-2852 leave it the devices that could run it (section 18.1b).
   Eligible are the devices the hub would admit the check's CI VM on (assigned to the workgroup, the pull request's link registered, `agent_hub.capacity.starts._owner`), online, at the minimum runner version, with credit, announcing `ci.placed_check`, whose class offers the cores.
   On a device kept for the measuring VMs (section 18.1b) the check also leaves the kept room free, until it has waited for 10 minutes.
   It waits at its controller, which hands it over only after a yes, so the hub keeps since when the question for room has had none (`hub.ci_wait_since`), one time per controller's device, workgroup and size of the VM.
   That wait goes on while the controller asks again within 60 seconds; the question for room and the placement both count from it, and a placement ends it unless a further check of the same kind is handed over already.
   Room is what the check's VM itself takes: its cores of the free CPU, its RAM of the free RAM and its disk of the free disk ([ADR-2928](../adr/2928-a-device-takes-work-by-what-its-disk-really-holds.md), `agent_hub.capacity.single.short`), after the checks placed there whose VM the device's capacity sample cannot show yet.
   The central builds are placed by the same room (§18.8); no number of free VMs is asked.
   These are every `placed` check and every `running` one claimed after the sample (`store.SAMPLED_SQL`: the device's own measurement time less 60 s, else when the hub stored the capacity), since the target claims a check before its VM exists (step 3) and the sample shows that VM only from the device's next report after the claim.
   The controller's own device is one candidate like every other, ordered by occupancy (ADR-1452).
   Among devices of equal occupancy the order is that of every other placement since ML-22 (ADR-2020 D-2020-15, `agent_hub.scheduler.core.free_ordered`, `core.free_key`): while the switch `placement_free_figure` is on and every device with room has a stored free figure, the freer device first; else, and always while the switch is off, the lower load score first, as before.
2. **Hand-over**: The controller reads the head's short-lived download link at GitHub (`GET /repos/{repo}/tarball/<sha>` with the redirect not followed: a codeload link that carries GitHub's own grant for that one archive for a few minutes; the installation token stays with the controller) and names it with `check` as `fetch.url`.
   The area seals the order - the key, the owner, the check, the head and the link - under the workgroup key (04-crypto.md section 4.11e) and hands it to the hub (`POST /v1/device/ci-placements`), which only stores the request (`requested`) and answers it.
   The hub's job `ciplace.place` (every 2 s, at most 20 rows a round, `agent_hub.ciplace.jobs`) places it on the first eligible device with room, outside the request; when none has room it ends the request `gone` with `no_room`, and the check runs on the controller's device as before.
   The area polls the request until the hub answers and keeps no deadline of its own (E-76: a device decides nothing): the bound is the hub's.
   That the request is placed by the timer of the job, and that the area learns by the timer of its poll what became of it, is a defect against [E-105](../KONZEPT.md#e-105).
   A request the job could not place within `UNPLACED_AFTER` (30 s, counted from the request or, for one a target refused, from its last placement) because other placements held the placement lock for every try ends `gone` with `unplaced`; the job's step that ends it places nothing and takes no placement lock.
   The check runs on the controller's device only on such an answer of the hub (`gone` with `no_room`, `refused`, `lost` or `unplaced`).
   The ticket is the digest of the check's key and the run nonce of the area's record of the check, made when the check starts and reused only for the repeats of a request whose answer was lost; a re-run of the same key (after `superseded` or `stopped`) gets a new nonce and so a new row, and never adopts the ended placement of an earlier run.
   A request whose answer was lost (the hub not reached, or a server error) is asked again with the same ticket, which the hub answers with the row it made; the check never runs on the controller's device while a placement of it may exist.
   After a lost answer neither a refusal nor the time that passed proves that no placement exists.
   Then, after a cancel, and after a restart that kept no placement, the area settles the ticket at the hub (`cancel` with the ticket instead of the ID), which the hub answers whatever the switch says.
   A row no device claimed ends there, and a ticket the hub does not know gets an ended row, so a request still on its way is never placed: the check runs on the controller's device, or ends `cancelled`.
   A row a device claimed stays as it is and is followed.
   Without a clear answer the area asks again, until the check's time limit and 15 minutes have passed, or 15 minutes after a cancel; then the check ends `error` (`vm_lost`), or `cancelled`, and never runs a second time.
   A hub that does not know this form is asked with the order again, and its row is followed.
   No route takes or waits for the global audit lock (ADR-1191, the owner's rule that every request answers within the maximum of its endpoint): the decisions are the job's, and the routes' write log rows wait for their place in the audit chain instead (`agent_hub.audit.readwait`).
   The job takes the global audit lock nowhere either, since a decision appends no audit row: it waits at most 50 ms in the queue of the placement lock alone (`occupancy.lock_alone`, [ADR-2964](../adr/2964-a-placement-never-waits-for-the-audit-lock.md)) and leaves a step to the next round while another placement holds that lock.
3. **Run**: The device it is placed on reads it in `ci_placements` of its desired state, opens it, checks that its link points to GitHub's codeload host, and runs the check in a fresh CI VM of scope `ci` exactly as step 5 does on the controller's device.
   The one difference: the CI VM downloads the head from that link itself, from inside the VM with the network it has for everything else (`curl` over HTTPS only, no redirect followed, at most 2 GiB; the link on the VM's stdin, `area.FETCH_SCRIPT`).
   The runner on that device neither downloads the archive nor keeps a spool of its own; on macOS it only passes the sealed order's link into the VM's start and relays the reports over the connection it already holds (D-2020-14: macOS gets nothing new).
   It runs it with the same unpacking, command, environment, limits and end states, the VM billed to the same session (D-13).
   **The claim** (D-14): before it obtains the VM the target claims the check at the hub - it reports `running` (`POST /v1/device/ci-placements/report`) and waits for the acknowledgement (`claimed` true: the row is `running` on it); only then does it obtain the VM and start the command.
   A refused claim (`claimed` false or `404`: the row is no longer placed on it, because it was placed anew after the target was offline, or ended `lost` and ran on the controller's device) starts nothing; a lost answer is asked again, and the hub acknowledges a repeated claim of its own row again.
   So a `placed` row never ran anywhere, and a `running` row may have.
   It reports `ended` with the result sealed under the same key (state, reason, exit code, times, counts, the log reference and the masked failure tail), at most 32,768 characters: the target cuts the failure tail from its start until the sealed result fits, else it reports `error` `result_too_large` without a tail.
   A target that holds no workgroup key of the order's epoch reports `refused` before its claim (nothing ran: the job places the check on the next eligible device or sends it back); a claimed check whose result it can no longer seal is reported `gone`, without a result, and ends `gone` with `unsealed` - never placed anew, and its controller ends it `error` with that reason.
   A VM it refused before it existed is reported `refused` (ADR-1774 section 1.4), also after its claim: nothing ran, the check is `requested` again (unless the controller cancelled it, step 4) and the job places it on the next eligible device, and when none is left the check runs on the controller's device.
   A target lost before it claimed the check (120 s offline) is treated the same way by the job; a claimed check is never placed anew or ended `lost`, and one whose target is lost for 900 s after the claim ends `error` (`vm_lost`) - the placement of a check that may have run is never started again (D-14).
   Its controller runs the check again only by the hub's retry schedule, as a new check (`ci_retry`).
   So the target claims and starts only an order in state `placed`, also after a restart (it was never claimed, so it never ran); an order the hub lists `running` goes on in the runner that took its check up after a restart (step 5), and one its runner knows nothing of (no record outlived the restart) is reported ended with the sealed result `error` `runner_restarted`, without a VM.
   Both bounds count from the time the target went offline (its `disconnected_at`, or its last heartbeat when the connection stayed open but the heartbeat is stale), never from the placement's age or before the claim: a short disconnect of an old placement changes nothing.
   The job's round selects only the rows whose bound has passed (`store.due`, in SQL), so the rows on offline targets within their bound never take the places of a row past its bound.
   The job decides each row in a transaction of its own under the row's lock (`FOR UPDATE SKIP LOCKED`) and checks the bound again under that lock, and every report and cancel locks the row too, so a report of the target that came in between is never overwritten.
4. **Result**: The controller's area follows the placement (`POST /v1/device/ci-placements/poll`, a read), opens the result and answers `result`, `cancel` and `report` exactly as for a check of its own device, so the statuses, the audit rows `ci.job` and the events `ci.check` are written where they were before.
   A cancel of the controller reaches the target through the order (`POST /v1/device/ci-placements/cancel`).
   A cancelled check ends `cancelled` also when the hub falls silent, its placement is `gone` or its target reports `error`, so nothing runs it again.
   A cancelled check whose VM the target then refuses ends `ended` with `cancelled` and its controller is told; it is never requested again, and the job ends a `requested` row that carries a cancel at once the same way, so a cancelled check is never placed again.
   A check whose order the hub no longer lists is cancelled in the target's area first, so its VM is deleted, and then forgotten; a device state without `ci_placements` (the switch off and no placement on the device open) counts as an empty list while the target still keeps a check or an end.

The hub stores metadata and ciphertext only (`hub.ci_placement`, at most 16 KiB of order and 32 KiB of result: no code, E-67), counts an open placement in its target's occupancy and keeps every row (E-66).
The acceptance after the release: `agent_hub.ciplace.store.waited_with_room` over the placements since the release is zero - no check waited more than 60 seconds for a device while one had room (a request not placed 60 seconds after it came counts too); a check that waits on its controller's device waits only while the hub found no device with room.

### 18.1b The VMs of a measuring run (ADR-2852)

A measuring run ([ADR-2852](../adr/2852-the-hub-measures-develop-every-night.md)) is a list of VMs the hub places itself; no session and no model takes part.
The VMs belong to a fixed task of the organization, as a scheduled run does (D-12): they run on the platform's runner devices that serve its workgroup, as the central builds do, never on an organization's own device, and are billed to its newest main session, which need not run.
An administrator names the task and the share of every device's VM memory that stays free (`PUT /v1/orgs/{org}/measuring-setting`); without it no run starts.
The same setting bounds the measuring VMs that are placed at the same time (point 1); a bound nobody names has its default.
An administrator starts a run by hand; the hub of production also starts one per repository and night with its job `measuring.night` (every 60 s, `agent_hub.measuring.night`), between 02:00 and 05:00 in Europe/Zurich, once it holds the lists of the newest head of develop.
From 04:45 on a night without them gets its run all the same, which ends with the reason.
The same job keeps, at any hour, every night that passed without a run of a measured repository in `hub.measuring_night` with its reason (`agent_hub.measuring.nights`), also for an organization without a setting and after an outage of the hub.
A pass starts the runs first and records the nights afterwards, so a record that fails or is blocked takes no start away.
Between the nights the job `measuring.renew` (every 300 s, `agent_hub.measuring.renewal`) starts a run of the rows of develop that would be too old within `renew_hours` of the setting, 24 at first: its VMs are bounded and entered like those of every other run, the urgent ones are placed first (point 1), and a row gets at most three such runs per expiry.
From 04:45 on the night ends such a run and measures its rows with its own.

1. **Placement**: the hub's job `measuring.place` (every 5 s, at most 20 VMs a round, `agent_hub.measuring.place`) places the waiting VMs: first the urgent ones, the one whose row is too old first before the others, then the one that enters results, then the longest.
   Urgent is a VM of a run of `measuring.renew` that measures or enters a row which is too old within `renew_hours` (`renewal.urgent`); the run of a night and one by hand have none.
   Eligible are those of these devices that are online, announce `ci.measuring`, have a class that offers the cores and have room, in the order of ADR-1452; the free share stays free beside the VM.
   A VM that gets the whole memory of its device goes only to a device that holds no VM.
   A VM that measures endpoints goes only to a device with a load score of at most 50 and without another measuring VM, and no other one joins it there.
   People's work may still arrive beside it; the VM checks itself for a disturbance and reports a disturbed row as not finished.
   The bounds of the setting hold for every kind of measuring VM and at every hour, by day as by night:

   | Bound | Counts | Default | Range |
   |---|---|---|---|
   | `device_vms` | the measuring VMs of one device, of every organization | 2 | 1 to 4 |
   | `device_cores` | their cores | 4 | 1 to 6 |
   | `total_vms` | the measuring VMs of the organization on all devices | 8 | 1 to 32 |
   | `total_cores` | their cores | 24 | 16 to 64 |

   A change names only what it sets: the rest, the free share as well, keeps its value, also beside another change at the same time, and every placement reads the setting under the placement lock.
   On a device that hosts measuring VMs of several organizations, the least `device_vms` and `device_cores` of their settings and of the one whose VM comes next hold.
   A VM with more cores than the `device_cores` of its own organization, a large one, goes only to a device without another measuring VM, on at most two devices of the platform at a time, and no other one joins it; it counts in full in `total_cores`.
   A device stays for the CI: the second large VM, and every VM of the largest size of its device's class, is placed only while a further online device that serves the workgroup and announced `ci.placed_check` and `run.placed` hosts no large measuring VM.
   At most one VM of the largest size of its device's class runs at a time.
   A started VM the hub gave up, by a stop or because its device was offline, counts within these bounds until the device's `ci.job` row `ended` of that placement is there, at most 2 hours after its start.
   No VM exceeds `total_cores`, not even the only one of its organization; it is therefore at least 16, the cores of the largest VM a run may need, or the rows of such a VM would never be renewed.
   CI checks and test runs go first (`agent_hub.measuring.precedence`): in the transaction of every placement the hub reads what waits, and a device that could run it gets no measuring VM, whatever room it has now.
   A device could run it when it serves its workgroup, announced the feature of such a placement, has a class that offers the cores and did not refuse it.
   Such a wait is a check in state `requested` (section 18.1a), a check the hub had no room for within the last 60 seconds (`hub.ci_wait`), and the waiting start of the VM of a `test.run` (`hub.work_start`).
   A check that waits on its controller's device, and the waiting start of any VM there for the CI area, holds this device.
   A work VM a session asks for while it runs a `test.run` counts too, because the hub cannot tell the two apart.
   What waits for an organization without credit holds no device.
   An urgent VM no free device takes goes to a device that test runs alone wait for, beyond the share below and without its pause (`agent_hub.measuring.place._preferred`).
   It does so on one device per repository at a time: the one its run has its VMs on, any one while it has none, and no further one while it has VMs on two.
   A device a CI check waits for stays closed to it, and it needs the same room as every measuring VM: nothing is ended for it, and no device is kept for it beyond the share below.
   When it is not there for an hour (`renewal.PATIENT`), its rows stand in `given_up` with the reason `not_placed` until its device asks for its source, or with that of its end once the hub gave it up.
   A VM repeated after a loss is urgent only for rows it still has to measure.
   The guaranteed share is the other exception: while an organization has fewer placed measuring VMs than half of its `total_vms`, rounded up, the next one is placed although something waits (`Bounds.guaranteed`, 4 of the default 8).
   It goes to a device nothing waits for when one has room, else to one that is waited for.
   The latter gets it only while it hosts no measuring VM of any organization, also none the hub gave up, and none ended there within the last 60 seconds (`agent_hub.measuring.place.FREED`).
   So the measuring VMs of a device that is waited for leave it together, and what waits has that time to take it; a device nothing waits for is refilled at once.
   The first loss of a job's VM, whoever reports it, leaves no such pause while rows of the job are open.
   When the hub gives up a VM that may still run, by a stop or a second loss, the pause counts from then, not from the end of the VM.
   Every other rule of this point holds for it too: room, the free share, the bounds, the device that stays for the CI and the low load for endpoints.
   So that it finds room, the hub keeps some for it while a VM of a night or a renewal waits (`agent_hub.measuring.share`): a new CI check and the VM of a new `test.run` have to leave room free on the kept devices.
   On one that hosts a VM of the organization this is the free share, on the others the free share and the memory, the CPU and the disk of the next VM.
   Kept are for one organization at most `Bounds.guaranteed` devices and at most half of those that count for it, and for all organizations together at most half of those that count for any of them, each rounded down.
   An organization without credit, or whose task has no main session, keeps none, because none of its VMs is placed.
   Of the online devices that are not paused, meet the minimum runner version and announce `ci.measuring`, those count that host a VM of the organization, and those that can have the room of the next one, whose disk holds it now and where its times are undisturbed (`share.undisturbed`: a VM that measures endpoints needs a load score of at most 50 and no other measuring VM).
   Those that host one come first, then those nearest to having the room, as many as the share lacks, by the scarcer of CPU and memory.
   Several organizations take turns, the one with the smallest part of its share first.
   A `test.run` that has waited for 10 minutes since its request (`share.WAITED`), and a check whose wait at its controller is as long (section 18.1a, step 1), starts wherever it fits.
   That time is one per controller, workgroup and size, so of several checks that wait alike at one controller one passes after it, and the next one waits anew.
   The starts of kind `ci`, by which the placed checks and the measuring VMs themselves ask for their VM, ordinary work VMs, sessions and image builds are never held back.
   The job takes the placement lock alone, never the global audit lock, and tries a VM again for half a second while another transaction holds it, a whole pass for 2.5 seconds.
   A measuring VM that runs already is never ended for a check.
2. **Start**: the device reads the job in `measuring` of its desired state, claims it (`POST /v1/device/measuring-jobs/{id}/start`) and obtains the VM only with the order it gets.
   The order names the task and session the placement was made for; when the administrator named another task before the start, nothing starts and the job is placed again.
   Once the VM is there, the device asks the hub for GitHub's download links, which the hub's job `measuring.source` fetches, and the VM downloads the commit itself, as that of a placed check does; it gets no credential (`agent_runner.ci.measuring`).
   Beside the commit a VM that measures downloads the repositories its entry in `repositories.json` names in `beside`, each into a new directory at the root.
   It runs the platform's program (`agent_runner.ci.measuring_program`), which knows no repository.
   `.agent/measuring.json` of the commit names the commands that prepare the VM (`setup`) and, per list, renew one row (`run`) and enter the results (`enter`, `file`).
   Every command gets the kind of the VM as `$KIND` and the measured commit as `$HEAD`; a `setup` whose runs compare files with the history fetches that itself, since the download holds none.
   It also names how a line with a result begins (`line`) and what in it says that the result is bad (`fail`, or `milliseconds` above the maximum).
   That maximum is the one the endpoint's row names in the list (`max_ms`), else the one the line names (`maximum`), else the default of 500 ms (ADR-4525).
   A row without such a line has no result, and no row runs twice.
   It may also name a command `ready`, which the program runs once after a red test run, for at most 30 seconds (`READY_LIMIT_S`).
   When that fails, the VM was at fault: the row has no result, and the VM is lost with the reason `setup_failed`, as after a failed `setup`; otherwise the red result stands.
   A program that does not know a key of the file ignores it, and the hub never reads the file.
   Around every endpoint the program times a fixed piece of work of its own.
   When that took more than twice its fastest, something else was at work on the device, and the value is left out as not finished.
3. **End**: it reports the end once (`POST /v1/device/measuring-jobs/{id}/end`).
   A VM it refused costs nothing and waits for another device; one the platform lost keeps its finished rows and is repeated once for the others.
   A VM whose time limit cut a command is lost with the reason `time_up`: the cut row has no result, and entering that was cut names no change.
   A device ends the VM of a job its state lists no more, and its audit row ends with `withdrawn`; until that row the hub counts the VM (point 1).
4. **Bounds**, all the hub's: a placed VM not started within 15 minutes is given back; a started one is lost when its device is offline for 15 minutes or gave no end within 2 hours; a VM without a device within 12 hours stays not finished (`no_room`).
   The last one holds only when no device started a VM of the organization within the same 12 hours: a VM that waits for its turn within the bounds of point 1 is not given up, and a refused or never started placement keeps none waiting.
   A VM that started and was lost later counts with its start (`lost_started_at`).
   From the start of its run a VM that measures waits at most 20 hours and one that enters results at most 24, whatever else goes on; then it stays not finished (`too_late`).
   The hub moves the runs on before it ends such VMs, so a run past its limit places none, not even one that would only now enter the results.
   The statement of every placement asks for that limit once more at its own time, so a run that passes it within a round gets no VM either, and the next round ends the job.
   The pull request names the reason beside each row of such a VM.
5. **Pull request**: the hub's job `measuring.publish` (every 30 s, `agent_hub.measuring.publish`) writes the commit and the pull request of a run whose results are entered, or brings the open one of an earlier run up to date.
   That the end of a run reaches its pull request by the timer of this job and not by the event is a defect against [E-105](../KONZEPT.md#e-105).
   Its light checks on GitHub start by the hub's dispatch without a review (`agent_hub.prflow.measured`); the platform's own CI checks belong to pull requests of a session, so it gets none of them.
   A person merges it.
   When GitHub reports it in conflict while the hub's own commit is its head, the same job writes that commit anew on the newest develop, for 72 hours after the run and at most every ten minutes; a row renewed on develop meanwhile stays.
   A pass of it that broke off before the branch moved or before the text was written is finished within the same limits, also when the conflict is gone, with the commit and the text the run kept and without a read of GitHub.
   A run that could not write it for six hours after its last VM fails with the reason; one that no further pass could write fails at once.
6. **Standstill**: the hub's job `measuring.night` (every 60 s, `agent_hub.measuring.standstill`) also notices a run under way that nothing moved for 2 hours and 15 minutes (ADR-2852 point 20).
   A VM of the run that is there, is lost or ends moves it, and while it waits for VMs one of any run of its organization does as well, a loss from its own time.
   A VM is there once its device asked for its source; the claim before it moves nothing, since the device can still refuse the VM.
   A run that waits for its pull request counts from the end of its last VM, also of one given up without a start.
   The run keeps since when and why; the assignee of the organization's task, else its owner, is told once, by the stream frame `notification`.
   An end and a loss count from their own time, however long ago the VM started; a VM whose run was stopped between the claim and the VM counts as none.
   That the job finds the begin by its timer has no event to replace it: a standstill is that no event came.
   The end is an event: after its commit the signal `measuring.moved` has the notification worker judge the runs of the organization (`agent_hub.measuring.signals`), and the job is the safety net, which logs each end it still finds 15 seconds after the movement or later as a defect of the event path.
   A begin and an end send the frame `pulls` with `measuring` to the organization's browsers.
   The transaction of the change sends this frame and that of the notice itself (`agent_hub.stream.bus.tell`), so they reach every hub process with the commit, also when the writing one stops right after it.
   Both looks read without a lock and write only when a standstill begins or is over, or when the error of such a write begins, changes or is over: the run keeps it as `stands_failed` with its time.

### 18.1c The hub's own CI controller (ADR-1316 P11a and P11b)

Since #4534 the hub runs the controller itself (`agent_hub.cicontrol`), and the service `agent-ci` of a device is no longer needed.
The rules of the steps of section 18.1 hold for the light checks: which heads are checked, the definition from the base branch, the Review 1 before the checks, the statuses and their words.
The hub runs no heavy check, on a release head and on an order neither ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)): a start that names one, or none, ends `refused` with `unknown_check`.

One rule goes beyond section 18.1 ([ADR-1921](../adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), amendment of 2027-01-01): a pull request no task leads gets its light checks too, without a Review 1, because nobody orders one for it.

- No open task created it or is named by its title, and five minutes passed since it was opened (`agent_hub.prflow.unled.IS_ONE`).
  A plan that sees a younger one wakes the next plan for the end of that wait, so no later interval decides when the checks begin ([E-105](../KONZEPT.md#e-105)).
  A task that closes or opens again begins a plan as well (`cicontrol.signals`), because the last open task of a pull request can close shortly before or after the end of that wait.
- No open task is responsible for it otherwise, such as one that took it over: that task has the Review 1 given, so the hold stays (`cicontrol.store.UNLED`).
- It goes into the default branch of the repository, so the definition of its checks is one that was merged there.
- Its head is proven to lie in the repository itself, by the kept facts or by the mirror of GitHub (`cicontrol.store.OWN`); a fork's head, or one nobody has proven yet, gets no check.
- The task it still has bears the checks, also a closed one, else the fixed task of the organization, with the audit basis `repository_task`.
- The basis is kept with the head when the hub takes it (`hub.ci_head.basis`), so every audit row of the head names the same one, whoever takes the pull request over meanwhile.
- The hub lets a head it holds go on this ground only while it leads the checks; while a device's controller does, the head waits for its Review 1.

**Security review of that rule.**
Whoever can push a branch to the repository decides what runs in the CI VM of such a pull request, without a review.
The bounds are those of the release rule (section 18.2): a fresh VM of scope `ci` without any secret, which gets the archives of the head and of its merge base alone (step 4 below) and is deleted after the check, and a result that grants no right.
What an attacker with push rights can do is spend CI minutes of the fixed task, within the admission of the devices, the timeouts of `.agent/ci.json` and the credit of the organization, and run code in an isolated VM.
Accepted, because the same person can push to `develop` or open a pull request through a session, whose code runs in the same kind of VM; a fork never qualifies, so nobody without push rights gains anything.

1. **Who leads**: the hub does nothing while a device's controller asks for its starts (`GET /v1/device/ci-starts`); it leads once none has asked for 5 minutes (`cicontrol.lead`).
   The question counts only from a platform device with a workgroup in an organization whose repository the platform checks; an organization's own device never silences the hub.
   No switch decides that, so stopping the service or losing its device hands over by itself.
   Time in which the hub was down itself does not count, and a hub that leads goes on leading after its own restart.
   A controller that comes back silences the hub again: the hub takes no further head and brings those it took to their end, so none of its check runs stays unfinished.
   That holds at once, also in the middle of a pass: the hub takes each head and each start only while it still leads, and a controller's question waits for that one step.
   Those a device's controller left when it stopped the hub ends once it leads (`cicontrol.checkruns.close`), as `cancelled`, never as passed; one of `agent/migrations` ends `neutral`.
2. **Queue**: `cicontrol.plan` keeps one row per head (`hub.ci_head`) and one per run of a check (`hub.ci_check`); a release goes first, then a repair of the base branch, then every other head.
   Several hub processes run it: one changes a head only under a lock and only while the pull request still stands as it read it.
3. **Place**: the job `ciplace.place` puts each check on an eligible device with room, one that announces `ci.hub_check`; there is no controller's device that comes first.
   A check a device has room for is placed by the next round of the job, however many writers wait for the global audit lock; only a placement lock held for longer, an earlier check that waits, or a round that is full leaves it to a later one.
   A check without a device for a minute says why in its check run: that no device had room, with the time of that judgement; or that it is not judged now, since earlier checks or other work of the hub went first.
   A check run is public, so it says nothing about the devices: no ID, no number of them and no reason of a single one (CONTRIBUTING.md, "Which machines exist is data of the hub").
   The reason of each device assigned to the workgroup stays in the hub (`hub.ci_placement.waits`), and the CI tab of the task shows it to the readers of the workgroup ([06-web.md](06-web.md) section 5.6a).
   While a check goes on waiting for room, that judgement is renewed at most every 10 minutes, since all writes of the hub to GitHub share one budget.
   A new reason and the end of the wait wake the job that writes the check run and tell the open pages of the task (frame `ci_waits`), each right after its commit and before the next check of the round.
   The minute after which a check run begins to say why ends with such a wake as well.
   The words of a judgement without room stay until the device that gets the check claims it; every other reason ends with the placement.
   A device that refuses the VM or is lost gives the check back, and the hub places it on another one.
   A check whose merge base or links GitHub does not give for 10 minutes leaves its device as well and ends `transfer_failed`, which runs again within the bounds of `ci_retry`.
4. **Run**: the device reads the check in `ci_checks` of its state, claims it, downloads the head by GitHub's short-lived link, runs the command in a fresh CI VM and reports the end in plain (`agent_runner.ci.hub_checks`).
   The VM also gets the merge base of the head with its base branch, which the hub's synchronizer reads and keeps on the head (`agent_hub.pulls.mergebase`, `hub.ci_head.base_sha`).
   Checks that come into the queue wake that read (job `pulls.ready`), and a kept merge base wakes `cicontrol.links`, so neither waits for an interval.
   It is read again when a check of the head is started again, because the base branch may have taken in commits the head holds.
   A check that waits with its links then gets a new run with an order of its own, so a device that read the former order cannot claim it any more; one a device claimed before goes on.
   An order of a hub from before the merge base names none: its claim is refused, and the next pass of `cicontrol.plan` replaces it in the same way.
   A pull request that gets another base branch is checked again as a new head, since the former checks judged another change.
   Both downloads begin together, because GitHub ends a link after five minutes.
   It lies unpacked in `/base`, beside `/workspace`, and the command finds it by `AGENT_CI_BASE_DIR` and `AGENT_CI_BASE_SHA`, next to the variables of step 5 of section 18.1.
   So a light check can judge what the change did to a list or to a migration, without history and without a credential.
   It is the code of the same repository the VM already holds a later commit of, so it opens nothing new.
   Every check gets it, also that of a release; a check waits for the merge base and for both links, so it never runs without the base because GitHub was slow.
   An older runner runs the check without these two variables, and so does the controller of a device; a command that needs the base says so in its output and judges the head alone.
   The output goes to the task of the pull request as before and never into the queue.
   A restart of the device's runner hands the check over to the next one (step 5 of section 18.1); one it still cuts runs again each time and counts as no run (`ci_retry.UNCOUNTED`).
5. **Write**: the check runs `agent/<check>` and `agent/ci`, the status `agent/migrations` and the release pull requests go out with the one App of DFX Agent ([ADR-1759](../adr/1759-one-github-app-for-dfx-agent.md)).
   A check that waits is `queued`, one that runs `in_progress`, and one that ended `completed` ([ADR-4550](../adr/4550-the-ci-controllers-checks-show-as-running.md)); a commit status of one of these names is written only where one stands on the head already.
   A start and an end wake the job that writes them (`jobs.wake`), so a check that ran is shown as running with its real start, however short it was; the pass every 5 seconds is the net.
   A creation whose answer never came is sent again only once the mirror proves that it made no check run, by the rule that also holds for a device's controller (`cireports.missing`); the two minutes count from the end of the request.
   Until then the hub asks the mirror again every minute and holds back that name and `agent/ci`; the other checks of the head are reported as always.
   `agent/migrations` is written only as `success`; a head whose migrations do not fit gets none, and the merge refuses it by the hub's own judgement, also beside a green status.

### 18.2 Release `develop` → `main`
- **The release pull request opens by itself** (stage R4, decided 2026-12-06 by the owner's order, in translation:
  "The release PR has to be created by itself; there is a dedicated workflow for it; that has to be activated again
  via agent.dfx.swiss" - asked which way: "It does not matter how we do it.
  It simply has to work.").
  It replaces the
  release workflows the repositories ran on GitHub Actions before D-2 (e).
  On every poll (§18.1 step 1, controller
  step 6 of `ci/controller.py`), for each release rule `(head, base)` of a configured repository (below): when the
  complete list of the repository's open pull requests holds none of exactly that pair from the repository's own branch
  (equal repository IDs; one a person opened counts, a fork's does not), the controller compares the two branches
  through the app (`GET /repos/{repo}/compare/{base}...{head}`, `ahead_by`) and, when the head branch has commits the
  base branch lacks, opens the pull request itself (`POST /repos/{repo}/pulls`, title `Release: <head> -> <base>`, a
  body with the commit count and the checklist of the old workflows: review all changes, verify CI passes, approve and
  merge when ready for the base - "production" for `main`).
  The runner's GitHub client refuses every new pull request that is no draft (ADR-1298); this request goes out under the
  release permit of exactly its repository, head and base (`ready_shapes.release_create`), which
  `ready_shapes.release_permit` gives only for a release rule of the repository from its own branch.
  The next poll serves it by its release rule: attributed to
  the fixed task and its session, billed there (D-13), not held for Review 1, its checks as in 18.1.
  The controller
  never merges, never pushes, never updates a branch and never touches a fork; while a branch of the pair is missing it
  opens nothing (`ci.release_branch_missing rule=<index>`, logged once until it changes,
  `agent_ci_release_pulls_total{outcome="branch_missing"}` per poll).
  "Keeps it current" needs no write: a pull
  request follows its head branch, and a new head supersedes the old one's checks (18.1 step 1).
  No duplicate: GitHub
  keeps at most one open pull request per head and base (`422` "A pull request already exists"), so a restart (the
  controller reads GitHub's open pull requests first), a list read just before another controller opened it, or a
  second controller opens no second one; that refusal is counted and logged like every failed call.
  **Registered at the hub** ([ADR-4675](../adr/4675-the-hub-keeps-the-state-of-every-pull-request-the-platform-created.md)): the controller hands what it opened to the runner with its head (op `release` of the CI area), so the hub keeps its state as that of every other pull request the platform created.
  Until the hub has it (`ci.release_registered number=<n>`), a poll asks again after 5 seconds, doubled with each failure up to an hour (`ci.release_unregistered number=<n> error=<code>`); the ledger keeps it under `opened`.
  One a person opened is not registered.
  Failures are
  `agent_ci_github_errors_total{call="release_compare"|"release_open"}` with the log line `ci.github_failed
  call=<call> error=<kind>` (`forbidden` while the app holds Pull requests: read only); an opened pull request is
  `ci.release_opened number=<n> commits=<k> task_id=<fixed task>` and `agent_ci_release_pulls_total{outcome="opened"}`.
  **Author: the app "DFX Agent"** (its bot account `dfx-agent[bot]`), not the fixed task's session through `github.create_pull_request`:
  (1) the session would act with a person's or a company identity of the task owner (ADR-078), which put a human's
  name on an automated pull request and ties it to that account's rights - the old workflows used the Actions bot on
  purpose; (2) where that identity may only read the repository, `github.create_pull_request` opens the pull request
  from the identity's fork (ADR-078), whose head is never a release rule's own branch, and the fork's branch would lag
  the repository's; (3) attribution and billing hold without it, because the release rule attributes the pull request
  to the fixed task whoever opened it (D-12 as extended below, D-13); (4) it needs no new path from the controller into
  the operation pipeline of a session on another device.
  Cost: the app needs **Pull requests: write** instead of read
  (§18.4); an owner of the organisation approves it once (runbook ci-controller.md).
  Bounds of that right: it lets the
  app open, edit, close and comment on pull requests and submit reviews, never merge (that needs Contents: write, which
  the app does not hold) or push; the controller uses only the `POST /repos/{repo}/pulls` above, and the key stays on
  the device (D-4).
- **Release rule** (extension of D-12, decided 2026-12-06 by the owner's order, in translation: "I want CI to run
  there again", about a release pull request `develop` → `main` of a configured repository that a person opened on
  GitHub).
  Each repository of the controller's configuration may name release rules (`releases`:
  `[{"head": "develop", "base": "main"}]`; `agent-ci install --repository ...,release=develop>main`, §18.7).
  Several
  pairs are allowed, each matched exactly: a repository that moves to `develop` → `staging` → `main` names
  `release=develop>staging,release=staging>main`, and then `develop` → `main` is no release pull request unless it is
  named too.
  Branch names are strict (`repos.branch_name`: segments of letters, digits, `.`, `_`, `-` that start with a
  letter or digit, at most 100 characters, no `..`, not ending in `.` or `.lock`); head and base differ, each rule
  once.
  An open pull request whose head repository is the base repository - GitHub's numeric repository IDs of `head`
  and `base` are equal, never the names; a fork never matches - with exactly that head branch and base branch is
  served **whoever opened it**: attributed to the repository's fixed task and its session (`attribution.
  release_attribution`; billing, logs and audit as the fixed task's other rows, the audit row `accepted` with basis
  `repository_task` and reason `release_rule`, the log line `ci.head_accepted ... rule=release_rule`), and its checks
  are **not held** for a Review 1 comment (§18.1 step 5), since each of its commits was reviewed in its own pull
  request.
  Everything else is unchanged: a fork, another pair of branches or a head branch GitHub does not name follows
  §18.1 (D-12, the Review 1 hold); a new head supersedes the old one; `.agent/ci.json` is read on the base branch
  (§18.1 step 3), so a release pull request runs the checks of the file on the rule's base branch (`main`): a change
  of the file on the head branch counts only once the release is merged, and while the base branch has no valid
  file no check runs (`ci.head_without_checks`) and a gated `github.merge` refuses.
- **Security review of the release rule.**
  Whoever can push to the head branch (`develop`) decides what runs in the
  CI VM of a release pull request, without a review comment of the platform.
  Bounds:
  - the CI VM is a fresh work VM of scope `ci` (§18.1 step 5): it holds no secret - no app key, no installation token,
    no credential of the platform or of a person, no workgroup key; it gets the head's archive only
    (from the hub's own controller that of its merge base as well, §18.1c), its output goes with it (the hub stores no full log, ADR-080 addendum of 2026-12-12), and it is deleted after the check;
  - the statuses are informational: the merge gate (§18.1 step 7) is off, and it only ever reads `success` of the
    head; a status grants no right on GitHub or on the platform;
  - the app's token stays in the controller; what the VM could change is its own state, which goes with it.
    What an attacker with push rights to that branch can do: spend CI minutes billed to the repository's fixed task
    (bounded by the device's admission of kind `ci`, the timeouts of `.agent/ci.json` and the organization's credit) and
    run code of their choice in an isolated VM (the network boundary of §9 as for every CI VM).
    Accepted, because push
    rights to `develop` already imply far more: that code reaches `main` and every deployment through the release, and
    every pull request a session opens into `develop` already runs its code in the same kind of VM.
    A fork cannot use the rule (the
    repository IDs differ), so a person without push rights to the repository gains nothing.
- After the merge into `main` the platform builds and signs the release artifact in a run VM; each target server
  fetches and verifies it itself (signed pull deployment, D-1 (c)); no runner on the server, no push to it.
  The client
  creates `main` at the live state.

### 18.3 What stayed, what went (R2)
- Part of stage 1: Attribution pull request → task → workgroup (§17.3), fixed task per repository, refusal of foreign pull requests
  - Fate: stays; the trigger is a pull request head instead of a job
- Part of stage 1: Billing along the chain (§17.6)
  - Fate: stays; CI VMs (scope `ci`, `vm_kind` `ci`) are billed to the creating session of the pull request
- Part of stage 1: One admission per device, kind `ci`, `can_start` (§17.4)
  - Fate: stays
- Part of stage 1: Audit `ci.job`, metrics `agent_ci.prom`
  - Fate: stay, with the targets and metrics of 18.1
- Part of stage 1: Controller `agent-ci` (own account), local socket to the runner, app key only on the device, `agent-ci setup` by manifest in the platform browser with the owner per VNC
  - Fate: stay; the manifest permissions changed (18.4); the operator's setup steps (§17.9) and `agent-ci install` (§18.7) added
- Part of stage 1: Go sidecar `cmd/agent-ci-listener`, `actions/scaleset`, `bridge.py`, `jobs.py`, acquisition, JIT configuration, rebind
  - Fate: removed
- Part of stage 1: GitHub runner in the work image (`provision.sh`), runner process in the CI VM, `make ci-listener-test`
  - Fate: removed; a check is a job of the job helper
- Part of stage 1: `push_attribution`, workflow-run reads, scheduled runs and `workflow_dispatch` under the fixed task
  - Fate: removed; a push needs no run, its pull request was checked
- Part of stage 1: Double `agent_doubles.ci.listener`, scale-set parts of `agent_doubles.ci.github`
  - Fate: removed; the double serves pulls, contents, tarball, codeload and statuses

### 18.4 Permissions of the app "DFX Agent"
Repository permissions: Pull requests: write (reading the open pull requests, their files and comments, §18.6, and,
since 2026-12-06, opening the release pull requests of §18.2); Contents: read (head tarball, the commits and
`REVIEW.md` the A38 guard's check reads, `.agent/ci.json`, the base's `.agent/migrations.json` and migration
directories, the comparison of a release rule's branches); Commit statuses: write (`setup.PERMISSIONS`).
Checks: write, also in `setup.PERMISSIONS`: the results as check runs (`github.check_run`, ADR-871 section 10, ADR-4550).
An app created
before 2026-12-06 holds Pull requests: read: an owner of the organisation raises it to write in the app's settings and
approves the changed permissions of each installation (runbook ci-controller.md); until then the controller checks as
before and only the opening fails (`forbidden`, §18.2).
Metadata: read is granted to every app.
No organisation permission, no Actions permission, no
events, webhook off.

Name: "DFX Agent" is the default name of the manifest (DFX's App 6080269 holds it since 2026-12-10, §17.9); app
names are unique on GitHub, so where it is taken,
`agent-ci setup [manifest] --name <app name>` gives another one (up to 34 letters, digits, spaces, `.`, `_` or `-`;
`name_invalid` otherwise), for example "Example agent CI".
The app's slug - what its installation URLs and the
configuration's `app.slug` name - is always taken from GitHub's conversion answer, never derived from the name.
The
statuses keep their contexts - `agent/ci` (the aggregate) and/or `agent/<name>` per check, by the repository's
`statuses` (§18.1 step 6) - whatever the app is called.

### 18.5 Stages
- Stage: R1
  - Content: Decisions recorded (§13), this plan
  - Exit: –
- Stage: R2
  - Content: PR #285 re-cut as in 18.1 and 18.3: controller polls pull requests, reads `.agent/ci.json`, runs each check in a fresh CI VM with the head archive under the bearing session, reports commit statuses; manifest permissions of 18.4; merge gate per repository, off; doubles and tests
  - Exit: app uninstalled
- Stage: R3
  - Content: One test repository: checks of agent pull requests of any pool device (§18.6), side by side with its existing workflows, the controller installed on one pool device (§18.7); then its merge gate on
  - Exit: configuration entry removed, gate off
- Stage: R4
  - Content: Release pull request opened by the controller through the app under the repository's fixed task, per release rule (§18.2, built 2026-12-06); the container images of DEV and STG of every new head of a build rule's branch are no part of the controller any more: the build rules are root-signed records at the hub and the builds are ADR-538 section 4c (§18.8);
    build and signing of the production release in a run VM (open, R5)
  - Exit: release rule removed from the configuration (nothing is opened any more)
- Stage: R5
  - Content: Signed pull deployment on the target servers (D-1 (c)); `main` as the only deploy source
  - Exit: old deploy path kept until R5 holds
- Stage: R6
  - Content: Own pull request, only after R3 to R5 hold: remove `.github/workflows/` (legacy files, R-P.2: an exception with its own review) and switch Actions off per repository
  - Exit: Actions on again

### 18.6 Pull requests of every pool device (decided 2026-12-05)

> Target of [ADR-538](../adr/538-a-runner-is-only-hardware.md) §4a (rule [E-62](../KONZEPT.md#e-62), step P7): a
> runner device of the platform no longer holds the workgroup key, so the CI area cannot open the links nor write
> `ci.check` events with it; who does that from P7 is open decision D-538-3 (recommendation: the central executor).
> This section describes the state built today.

Ordered by the owner: a pull request a platform session created gets its `agent/<name>` statuses whichever pool device
created it and posted its Review 1 comment.
Before, both lookups of the controller's runner read only that device's
`runner.operation`, so a pull request of another device was refused (`pull_request_not_from_agent`) or held for ever.

**Options weighed** (decision review by a separate read-only session; it chose (a) with the corrections below):

- Option: (a)
  - Content: Attribution through the hub's existing opaque link of each pull request (04-crypto.md §4.11a), opened by the controller's runner; Review 1 from GitHub, judged by the A38 guard's own check
  - Verdict: chosen
- Option: (b)
  - Content: Review 1 through the hub as well: a new hub table of reviewed heads that every runner registers
  - Verdict: not chosen: a migration, two routes and a registration loop only to keep "posted through the platform", which the merge guard does not need
- Option: (c)
  - Content: One controller per device sharing one app
  - Verdict: not chosen: the app key on three devices, three controllers polling and writing the same statuses
- Option: (d)
  - Content: Attribution from GitHub alone (the pull request's author)
  - Verdict: not chosen: no creating session, so D-12 and D-13 break

**Attribution** (`ci/links.py`, `Area.pull`): the runner's own record first - a succeeded `github.create_pull_request`
that did not adopt a pull request open already (`result.existing`) and names no other GitHub ID of the pull request
than the controller's `pull_id`, where both name one; else, for every workgroup of the repository's
organization (named by the controller from its configuration) that the device is assigned to and every epoch of it
whose key the device holds (newest first), the tag of `(repo, number)` and `GET /v1/device/pr-links/{wg}/{epoch}/{tag}`
(`device:wg`, read audit `read.device.pr_link`; another workgroup names nothing).
The runner asks up to eight of these at the same time (`links.ASKED_AT_ONCE`), so a slow hub delays the answer by one wait and not by one per workgroup and epoch.
A link counts only when a session
registered it (`session_id` set, no `linked_by`), it carries a sealed body (a link of an older runner without one
authenticates no task), the body opens with that epoch's key under the origin `device:<session_id>` and the row's task,
names exactly this repository and number, and is not sealed as adopted (04-crypto.md §4.11a: the registering runner
seals a pull request its session adopted as such, so a person's pull request a session adopted is never checked or
billed to that session, D-12).
A link names repository and number only, so the link of a session of this device whose creation names another ID of the
pull request does not count: it was registered for the old pull request of a repository made anew under the name.
A session that asks again for a pull request it created itself (`existing` with a
succeeded creation of the same session, repository and number, where the two do not name differing pull request IDs or
differing head repository IDs: `contexts.store.OWN_CREATION`, so a repository made anew under the same name is never
taken for the old one) adopts nothing: its runner settles that operation
without a registration (`contexts.store.settle_own_adoptions`), and the link stays sealed as created.
`existing`
itself names only a pull request the operation did not open (`github.pulls`): an open pull request found for the same
head and base is the session's own creation only when its author is the identity's own account (numeric `user.id`) and
GitHub's `created_at` lies inside the span of a `POST` of this session for that repository, head and base whose answer
was lost, each end widened by `operations.creations.OWN_SKEW_S` (30 s).
The device keeps every such `POST` before it leaves and how it ended (`runner.creation_post`, 02-data-model.md): `opened`
with GitHub's ID, `refused` (a refusal, such as the `422` of a pull request that exists, or a `POST` that never left the
device), or `sent` while it is on its way and for good once its answer is lost.
A `POST` whose end was not kept (the daemon stopped, or the store did not take it) has no such proof: its own session
adopts what it finds, and for a find of another session it may have opened the pull request.
The row stays whatever the operation does afterwards, and an operation without one sent nothing: an attempt that failed
before its `POST` makes no pull request the session's own.
Its link is then sealed as created; a pull
request of the same account opened outside every such span stays an adoption.
The account does not tell two sessions apart, so such a find is undecided while a `POST` of another session of this
device for the same repository and head may have opened the pull request (`operations.creations`): one that is
`sent` and whose span holds GitHub's `created_at`.
The base of that `POST` does not count, because the base of an open pull request can be changed.
The undecided result is `existing` to everybody, and this device's `result` column alone names those rows
(`undecided_by`).
`creations.settle` takes both away once each of them is known to have opened nothing or another pull request: the row is
then an ordinary creation, its link is sealed as created and its involvement (ADR-650) is `created`.
It runs when an operation or a `POST` of the repository ends, and the registrations then go out at once, not at their
next poll; it runs as well before every round of registrations and before the controller's question (after a restart).
Whichever of them decides starts both registrations (`creations.told`), so a reader that comes first delays none.
A find decided while its registration as `adopted` is on its way is due again at once, whatever the hub answered to that
one: no backoff of the adoption holds the creation back.
A hub that does not change the role of a stored row yet answers `id_conflict`; the creation is then asked again with
backoff until the hub is updated.
Until then the involvement is registered as `adopted` at once (below), and the link waits at most `ADOPTED_WAIT_S`
(below) and says adopted after that; what was registered so is registered again as the creation once it is decided.
Where both sessions lost an answer nobody is the creator.
The reads have indexes of their own (`20270101094500_creation_post`,
`tests/platform/runner/github/test_creations_timing.py`).
An adoption is registered
`contexts.store.ADOPTED_WAIT_S` (the bound of "Late links" below, `ci.bounds.LINK_WAIT_S`, 30 minutes) after its
operation at the earliest: the hub keeps the first link of a tag, and only the registering session may seal its body
again, so an adopter of the same task that registered first would keep a late creator's registration from counting;
waiting lets the creation's link arrive first, and the adopter's registration then finds it and is settled.
The involvement row of the adoption goes out at once, and the hub links the task with it, sealed as adopted
(`agent_hub.contexts.involvement.LINKING`), so the clearing of its "No PR" mark, its attention record ("waiting for the
merge") and its conflict watch wait for nothing.
The place of that link stays the creator's: the creator's `created` row takes it over in the same transaction, from
whatever session or task (`agent_hub.contexts.store.take_adopted`), and under another epoch the creator has a link of
its own.
The link of a session that only brought the base in (`github.merge_base`) is the creator's in the same way, where its
row came before the creator's.
A session's `created` row counts no more once it adopted a pull request of another ID of GitHub under the same tag (a
repository made anew under the name): it neither keeps that session's link nor takes another's, also where it comes only
after the adoption.
The rows of a session count under every link the hub holds of the pull request, also those the request does not name.
A link of the creator that comes before that row is answered `404 not_found` while such a link holds the place, which
every runner asks again, and takes the link over itself where the row is there already.
The runner also keeps a link due that a hub answered `id_conflict` before it took the row
(`contexts.prlinks.register`), and the row makes the link due at once (`contexts.involvement._registered`).
A session that adopted the pull request first and turns out to have opened it gets its own link sealed as created in the
transaction of that row.
A runner sends every link of a creation that was refused before this change once more (runner migration
`20270102023000_creation_links_again`).
Every order with every pair of versions: `contracts/changes/PR-LINK-CREATOR.md`.
A creator's
registration that comes later than that bound comes too late for the controller as well (it has refused the pull
request by then).
The consequence for an adopted pull request: the device's own registration and with it its HOT-53 outcomes come up to
30 minutes after the operation instead of within seconds; a created pull request is registered at once as before.
Links
registered before this change were sealed as created: the runner registers its
adopted links once more after the update (migration `0070_adopted_pr_links`), the hub replaces the body of such a
replay by the same session and task (`contexts.store.link_pr`), the runner marks the registration done only once the
device read answers the body sealed as adopted, and a link sealed as adopted vetoes the links of the same session
under the older epochs (a rotated epoch gets a link of its own), so no older link of the adopter names a creator either.
A link of that session under a newer epoch counts only where the hub has the session's row as the creator (`opened_as`
of the device read, `contracts/changes/PR-LINK-OPENED-AS.md`): an undecided find registered as adopted that was decided
to be the session's creation after a key rotation is registered again under the new key, and later work on the pull
request (`github.merge_base`) makes a link under the new key as well.
A link whose session only adopted the pull request or worked on it by the hub's rows names no creator; without that
answer a link counts unless its session has one sealed as adopted, or another answer of the same lookup names its
session where an older hub process gave this one.
`created` of a hub that does not say that it regards GitHub's ID of the pull request (no `opened_as_by_id`) counts only
where no answer of one that does names the session.
Where that alone decides, or a hub that does not answer `opened_as` stands against that one, the lookup ends as one the hub did not answer, so the head is neither attributed nor refused
until the newer hub answers both links.
The runner keeps the newer hub's answer that a session is not the creator for one hour, so a lookup in between that only
older hubs answer decides nothing either.
The link of another session that created the pull request still counts (after a key rotation, creator and adopter lie
under different epochs).
Until the device that adopted the
pull request runs this version against an updated hub, its older link still counts.
The owner is the workgroup's
organization (verified logs), the workgroup, the task and the session.
No link is kept between lookups: the registering session may seal a link's body again (an adopted pull
request), so every lookup reads the links anew.
A hub that does not answer is
`hub_unavailable`: the controller asks again on its next poll and refuses nothing.

**Late links:** the creating device registers its link a few seconds after the operation, after a hub outage with a
backoff of 5 s doubling.
A pull request without an owner is therefore asked again on every poll for
`ci.bounds.LINK_WAIT_S` (30 minutes) after GitHub's `created_at`, logged once as `ci.head_unattributed`, and refused
and audited (`pull_request_not_from_agent`) only after that; a pull request without a readable `created_at` is refused
at once.
The bound covers a hub outage of about 20 minutes during the registration; a link that arrives later is taken
for the pull request's next head.

**Deploy order - a hard requirement: the hub before the runners.**
A runner of this version against a hub from
before it: (1) its CI area's lookups get `404` (the device read route is missing) and take that for "no link", so
pull requests of other devices are refused after `LINK_WAIT_S`; (2) the hub refuses a CI VM's metric samples and logs
that name another device's session, and with one such sample the device's whole metrics item; (3) the
re-registrations of adopted pull requests stay `pending` with backoff (`adopted_unconfirmed`: a registration of an
adopted pull request is `done` only once the device read answers its body sealed as adopted), so the older links
still name a creator until the hub is updated - nothing is lost, the runner goes on by itself afterwards.

**D-12 and D-13** are unchanged in substance: only a pull request a session created through `github.create_pull_request` is checked (a person's link is not), and its CI VMs are billed to that session, whose task and workgroup the hub books.
The one exception since 2026-12-06 is a release rule's pull request (§18.2): it is checked whoever opened it, and its CI VMs are billed to the repository's fixed task and its session.
What changed is that the creating session may run on another device than the controller.
The hub therefore accepts from the controller's device a `workvm` metric sample and a `job_memory` item (JOB-TIMELINE) that name a session of a workgroup the device is assigned to on another device, when that session registered a pull-request link
(`outbox/handlers_metrics.workvm_session_allowed`, over the row `session_of_workvm` reads for a `job_memory` item and the rows `owners` reads for all samples of a `metrics` item;
the hub finds such a link by the index `pr_link_session` of hub migration `0079_pr_link_session`); runtime was already booked for a session of a served organization (`billing.outbox.served_session`).
No log is uploaded any more (ADR-080, addendum of 2026-12-12).
A check whose controller's device has no room runs on another device of the workgroup the hub placed it on (ML-20, §18.1a): that device is assigned to the same workgroup, so the hub admits its CI VM and books its runtime for the same session as on the controller's device.

**Review 1** (`AppGitHub.first_review`, `Controller._reviewed`; target of ADR-538 §4a, last steps of P7: the central
executor gives the `review` answer instead of the runner, note in §18.1): the runner's record of this device first, every tick;
else, at most once per `poll_seconds`, the pull request's issue comments through the app (Pull requests: read).
A
comment on GitHub releases the checks of a head only when **all** of these hold (decided by the orchestrator on
2026-12-05 under the owner's order to finish the work without him - in translation: "Report when CI runs in the
[private product repository], do everything on your own!"):

1. it was posted by the same account as the pull request's author, compared by the numeric GitHub user ID (the
   comment's `user.id` against `user.id` of `GET /repos/{repo}/pulls/{number}`), never by the login;
2. its A38 machine block is well-formed (`parse_review_block`) and names exactly that head SHA;
3. it is the first run;
4. it reports 0 defects (an integer 0 in the machine block);

and the A38 guard's own check (`agent_cli.a38_review.check_comment`, the check `github.comment` runs before it posts a
review, as posted by that author at its time, its reads through the app's token `github.a38.GuardApi`) counts it as
the first run on that head without a reason.
Anything else releases nothing.
Changed meaning: a Review 1 comment the
pull request's author posted outside the platform now releases the checks too - the same account the guard accepts
for the merge, so no new party can release them.

Follow-ups, not built here: the holds of `workvm_exec` and `test.run` (ADR-655 §3) still read only the records of the
session's own device.
A release pull request `develop` -> `main` that no session created (opened by a person or a
bot) is served since 2026-12-06 by the repository's release rule (§18.2) - attributed to the fixed task and not held
for Review 1; without a rule it is still not checked.

**`.agent/ci.json`** is read on the base branch of the pull request (§18.1 step 3), unchanged by this section.

### 18.7 Installation on a pool device (`agent-ci install`)
`src/agent_runner/ci/install.py`, run by the operator with `sudo` (passwordless) once per pool device; the runbook
[ci-controller.md](../runbooks/ci-controller.md) names the exact commands.

- **Account**: the controller's own hidden account and group (`--account`, default `agentci`; D-3 (b)) with one free ID
  of at least 600 for both; an existing account is taken as it is.
  The runner's account (`--runner-account`, default
  `agentrunner`) becomes a member of that group, so the runner can give its socket the group and read the spool.
  The
  record (below) keeps both names: every later run repeats the same `--account` and `--runner-account` (or the same
  defaults), a different one is refused as `account_changed` before anything changes, and changing an account means
  `agent-ci uninstall` first, then `agent-ci install`.
- **Directories** below `--base` (default `/var/agent-ci`): the base and `log/` (controller, 0750), `spool/`
  (controller, 0750; the archives 0640, group-readable by the runner), `run/` (the socket directory: runner, group of
  the controller, 0750; not `/var/run`, which macOS empties at boot), `images/` (where an earlier version's builds
  left image archives, which the controller sweeps, §18.8: runner, group of the controller, 0770) and the textfile
  directory (`--textfile-dir`, default `<base>/metrics`, 0755).
  Install creates no `registry/` any more; `agent-ci uninstall --purge` still removes the registry tokens an earlier
  version wrote there (§18.8).
- **Configuration** (`--config`, controller, 0600): repositories (`--repository
  repo=,org=,wg=,task=,session=[,statuses=checks|both|aggregate][,reports=<mode>][,release=<head>><base>]...`, the
  fixed task of each, D-12; no size for the checks, which name their own `cpus` in `.agent/ci.json` (the former
  `size=` is refused `vm_size_invalid`; a `size` of an older configuration is ignored with a logged warning);
  `statuses=` the commit statuses of its heads and `reports=` (`statuses`, `check_runs` or `both`) whether they are
  commit statuses or check runs, §18.1 step 6; `release=` repeatable, the release rules of §18.2, e.g.
  `release=develop>main`, `repository_invalid` for a branch name or pair that does not fit; the former `build=` and
  `build_cpus=` are refused `build_rule_central`, §18.8), `task_url`, `poll_seconds`, `socket`, `spool`, `images` and
  `app.key_file` (`<base>/app.pem`).
  An existing `client_id`, `app_id`,
  `slug`, `key_file` and every repository's `installation_id` stay; `--repository` describes the whole entry of its
  repository, so a later install with `--repository` and without `release=` drops the rule, one without `statuses=`
  puts the repository back on the default `both` (§18.1 step 6), and one without `--repository` keeps the
  repositories and their rules.
- **The runner's switch** `<runner home>/ci/area.json` (runner, 0640): `socket`, `gid`, `spool`, `images`; every other
  key, above all `merge_gate`, stays and is never written by install.
  The runner reads it at its next start.
- **Program** (decided 2026-12-06, after the first installs on pool devices): install no longer assumes that the
  controller's account can run the program the operator started install with.
  The runner account's home is 0750 and
  its checkout, `.venv` and the uv-managed interpreter below it are 0700, and an older editable install of the runner
  has no console script `agent-ci` at all.
  Therefore:
  - With `--source <commit|path>` install provisions the controller's **own program environment**: a virtual
    environment `<program dir>/<id>` (`--program-dir`, default `/usr/local/agent-ci`, root, group of the controller,
    0750; checked before anything is recorded, else `program_dir_invalid`: absolute, without `..`, at least two levels
    below `/` - the shape the record reader takes -, outside the base and the runner's homes and holding none of them,
    its parent existing, and the directory, when it exists, and every directory above it root's and writable by nobody
    else) made by root, the package installed into it with `pip`
    and its extra `platform` (`dfx-agent[platform] @ git+…@<commit>` or `<checkout>[platform]`: the controller imports
    `psycopg_pool` through the runner's metrics and store at start) from that commit of this repository or from a
    checkout outside the runner's home whose real path and every directory above it are root's and writable by nobody
    else, so no other account can swap it before root's `pip install` (the check of the profiler's wrapper folder,
    `profiling.install.check_tree`), and so is every entry below it: found by `lstat` without following a link, each
    one root's and not writable by group or others, a symbolic link only one leading to a place inside the checkout,
    so no other account can change the code root builds (`source_untrusted` with the first path that is not,
    `source_invalid` for anything that is neither a commit nor a checkout).
    The program directory lies outside the base, which the controller's account owns and could rename, and
    outside the runner's home; everything in it belongs to root, so the service cannot rewrite its own program (and
    root never runs code the service could have changed).
    Its interpreter is `--python` or the first usable of
    `/opt/homebrew/bin/python3`, `/usr/local/bin/python3`, the python.org framework and `/usr/bin/python3`; usable
    means not below the runner's home, not owned by the runner's or the controller's account, and starting as the
    controller's account with Python 3.11 or later and `venv`; none usable is refused as `python_unusable`, before
    anything changes, with the reason of each interpreter tried and the way out: a Python 3.11 or later that meets
    these rules, as `--python` or one of these paths (the runbook's section 1.1 installs the python.org framework,
    which root owns).
    Install never downloads an interpreter itself.
    A build that fails (`program_build_failed`) or whose program the controller's account cannot
    run is removed again and the plist stays as it was.
    The same commit again reuses the environment; another commit
    (or a path) builds a new one.
    Environments are removed **only by a run with `--start`**, after the service was
    loaded successfully: every one except the loaded one and the one made before it (the fallback).
    A run without
    `--start` never removes an environment - the plist has `RunAtLoad`, so after a reboot launchd runs whatever the
    plist names (the record's `current`), whether a `--start` loaded it or not.
    `--start` also records the environment
    it loaded (`loaded`; a `--start` of a program that is no such environment drops it).
    The record keeps the program directory, its environments, `current`, `loaded`, the source and the program the plist
    starts (`service_program`); another
    `--program-dir` later is refused as `program_dir_changed`.
  - Without `--source` the service starts `--program`, else the program the record names as the one the plist starts
    (`service_program`, written with every plist: a run that changes only the configuration, such as a release rule,
    keeps the program and says so, `keep the recorded program ...`, also in a dry run), else - for a record from before
    `service_program` - the recorded program environment, else the interpreter install runs with (`<python> -m
    agent_runner.ci.controller`).
    `--program` names an executable that is the controller itself (such as
    `<env>/bin/agent-ci`), never a bare interpreter.
    `--python` without `--source` is refused as
    `python_without_source` (it names the interpreter of a program environment only).
  - In every case install runs that program as the controller's account (its uid and group, also before the account
    exists) with the plist's own `--config <file> --textfile-dir <dir>` and `--help`, before anything changes (for a
    new environment: right after its build), instead of writing a plist that cannot start: `program_not_executable`
    when it does not end with 0 (the account cannot reach it - mode bits alone do not show a home or an interpreter
    the account cannot reach -, or it is a bare interpreter, which refuses `--config`), `program_not_controller` when
    its answer does not begin with the controller's usage (`usage: agent-ci `).
    Install itself runs as `python -m
    agent_runner.ci.controller`, so no console script is needed anywhere.
- **App name**: install names no app; the app is made afterwards by `agent-ci setup manifest` (§17.9), whose
  `--name <app name>` replaces the default name "DFX Agent" where GitHub already knows it (§18.4).
  Install keeps the
  configuration's `app` entries, the slug among them, which comes from GitHub's conversion answer.
- **Service** `/Library/LaunchDaemons/swiss.dfx.agent-ci.plist`: the program with `--config <file> --textfile-dir <dir>` as the controller's account (for a program environment `<env>/bin/python -m agent_runner.ci.controller`),
  `RunAtLoad`, `KeepAlive`, log `<base>/log/agent-ci.log`; loaded only with `--start` (after the setup of §17.9, since
  the controller serves only when the app is set up): `launchctl bootout`, then `bootstrap system`.
  `bootout` returns
  before launchd has removed the service, and a `bootstrap` meanwhile fails with `5: Input/output error` (seen on a
  pool device on every re-run while the service was loaded), so install waits until `launchctl print` no longer finds
  the service and, while launchd answers a bootstrap with that error, waits again and tries anew: the window and the
  attempts of the firewall watcher's reload for the same race (`workvm.firewall.until`, 30 polls 1 s apart - above
  launchd's default `ExitTimeOut` of 20 s -, 3 attempts).
  A load that still fails is `service_not_loaded`: the message says that the
  service is NOT running and names the command that loads it (`sudo /bin/launchctl bootstrap system
  /Library/LaunchDaemons/swiss.dfx.agent-ci.plist`).
  That run leaves the plist and the record written, without
  `loaded` (nothing is loaded) and without removing an environment, so a second `install --start` or that command
  loads it and `uninstall` removes it.
- **Exit status**: every refusal and failure of `install` and `uninstall` ends the process with 1 (2 for an option the
  parser or `--repository` refuses), a run that is done or a dry run with 0, so an operator's script can rely on it.
- Every step is idempotent; `--dry-run` prints every step and changes nothing (as root it also runs the checks of the
  program as the controller's account).
  What install creates is recorded in
  `/var/db/agent-ci/install.json` (root's own directory, 0700, outside the base the controller's account owns),
  written **before** each step that creates something, so an install that fails half-way leaves a record of what it
  may have created and a second run with the same `--account`, `--runner-account`, `--base`, runner home
  (`--runner-home`, or the one the runner's account names) and `--program-dir` goes on from there; another account is
  refused as `account_changed`, another base as `base_changed`, another runner home as `runner_home_changed`, another
  program directory as `program_dir_changed`, each before anything changes (uninstall first, then install, to change
  one).
  `agent-ci uninstall` removes exactly that (the service, the plist, the configuration, the program
  environments, the membership, account and group it created, the record and its directories when empty) and puts
  back the four keys of `area.json` it changed; it takes only paths where install puts them (the configuration given,
  below the base, the record directory, a recorded textfile directory, the runner's `ci/` directory, environments
  below the recorded program directory; `record_invalid` otherwise).
  `--purge` also removes the app key, the setup
  state and the registry tokens the configuration names in `<base>/registry/` (§18.8); without it `registry/` with a
  token in it is kept and named.
- Root writes into directories less privileged accounts own (the runner's home, the controller's base): every file
  operation walks its path with directory descriptors and refuses a symbolic link that is not root's own in a
  directory of root (`MacHost`), and sets modes and owners on the opened descriptor; a link planted as
  `<runner home>/ci` or `area.json` stops the install instead of changing a file elsewhere.

Tests: `tests/platform/runner/ci/test_install.py` against a double of the system calls (`dscl`, `launchctl`, the
interpreter and `pip`, commands as the controller's account, files as root); `test_links.py` (the hub's link, real PostgreSQL store), `test_controller.py` and `test_github.py` (Review 1
from GitHub with the guard's real check against `agent_doubles.ci.github`), the hub's route and rules in
`tests/platform/hub/contexts/` and `tests/platform/hub/outbox/test_workvm_metrics.py`.

### 18.8 Container images of branch heads (ADR-865, ADR-538 section 4c)
[ADR-865](../adr/865-container-images-of-branch-heads.md) decided the image builds of branch heads; [ADR-538](../adr/538-a-runner-is-only-hardware.md) section 4c moves them to the central executor, because rule [E-78](../KONZEPT.md#e-78) allows no build rule and no registry token on a device.
GitHub Actions stays off (D-2 (e)); the DEV and STG hosts of a product repository follow a channel tag of its image by a pull agent of their own, outside this repository.

1. **Records** (ADR-538 section 4c point 1): the registry token and a private key of the dedicated GitHub App of the image builds are central secrets of the kinds `registry_token` and `github_app` ([04-crypto.md](04-crypto.md) §4.15e), written with `agent-hub platform secret --kind registry|github-app` and sealed to every valid central executor.
   That App has Contents read and Metadata read only and is installed only on the build rules' repositories; it is never the App "agent CI".
   Since the owner's decision of 2026-12-19 ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)) no new App of the image builds is created; the single-App work retires it, after which the central executor signs with a key of its own of "DFX Agent" (the App "agent CI"), with tokens narrowed to Contents read and Metadata read.
   The build rules name no secret: the hub schedules the builds (rule E-88), so they are records in clear at the hub, each version signed by the platform root (04-crypto.md §4.15i), written with `agent-hub platform build-rule` and stored in `hub.build_rule`; the runbook [central-executor.md](../runbooks/central-executor.md) names the steps.
   A build rule names `task` (the repository's fixed task, which the build VM belongs to and is billed to), `repo`, `branch`, `app` (the slug of a `github_app` record), `registry` (the host of a `registry_token` record), `image`, `tag`, `cpus`, `timeout_seconds` (default 3600) and `max_bytes` (default 8 GiB).
   The operator's command refuses before it signs and the hub before it stores, with one check (`agent_hub.central.buildrule.rule_refusal`; the central executor's steps apply its copy before they build, `agent_runner.central.buildseams.refusal`):
   - a rule on `main`, `master`, `HEAD` or a name that may resolve to another branch (first segment `refs`, `heads`, `tags` or `remotes`, or a symbolic ref; any case) with `build_branch_production`;
   - a channel tag `latest` or of the form of a commit SHA with `build_tag_reserved`;
   - cores that are no size of the package catalogue with `vm_size_invalid`.
     The operator's command and the hub also refuse a rule whose image and tag, whose image from another repository, or whose branch of the same repository another rule in force names (`build_rule_conflict`).
     The central executor holds the opened secrets in memory only (`agent_runner.relay.secrets.CentralSecrets`: `registry_token`, `github_app`).
2. **The CI controller on the pool device builds nothing** (ADR-538 section 4c point 8): `agent-ci install` refuses `build=` and `build_cpus=` of `--repository`, and `agent-ci registry set` is refused, both with `build_rule_central`.
   A configuration that still names build rules or registries (`builds`, `build_cpus`, `build_size`, `build_max_bytes`, `build_timeout_seconds` of an entry, `registries`) is read without them and starts with the warning `ci.build_rules_ignored`, so a device keeps running.
   The controller sweeps the image archives an earlier version left in `<base>/images/`; `agent-ci uninstall --purge` removes a registry token an earlier version wrote below `<base>/registry/`.
3. **The build command and the checks of an archive** stay the platform's.
   The fixed command of `agent_runner.ci.build` is `docker buildx build --platform linux/arm64 --file Dockerfile --build-arg GIT_COMMIT=<sha> --provenance=false --output type=oci,dest=/var/agent-image/image.tar .` with the BuildKit image pinned in `images/versions.json`, and no credential.
   The checks and the push are those of `agent_runner.ci.publish` (`check_archive`, `Publisher.state`, `Publisher.retag`, `Publisher.publish`).
   The loop of the build rules at the hub, the credential steps of the central executor on the hub's orders, the build VM and the archives over the archive channel are ADR-538 section 4c points 2 to 5: the loop, the executor's steps and the device's build job are built (#1419, [central-executor.md section 10](../runbooks/central-executor.md#10-image-builds-the-loop-at-the-hub-p4-q3-part-b)).
   Their seams read the records of point 1 (`agent_hub.centralbuilds.seams`, `agent_runner.central.buildseams`): the hub reads the branch heads only of the rules the root signed, and orders a step only of an executor that announces `central.builds` and reported its channel.
   The CI area's build without a repository is built (#1461), and the archive channel's transport of the image builds (D-538-6, #1632, `agent_runner.central.archive`): an executor announces `central.builds` only with its channel provisioned (`ARCHIVE_URL`, `ARCHIVE_LISTEN`, `ARCHIVE_TLS`).
   The hub orders a new build only while its feature switch `central_builds` is on (`src/agent_hub/features.json`, ADR-538 section 4c point 12); a build that runs when it goes off is finished.
   So nothing is built before the operator's steps of [central-executor.md](../runbooks/central-executor.md) sections 9 and 10.
4. **External image rules** (ADR-538 section 4c, amendment of #1632): a rule with `kind` `external` builds a third party's source from a recipe directory (`path`) of the rule's repository, pinned and immutable, for a consumer that pins the image by digest.
   - The recipe holds `Dockerfile` and `build.conf` (`REPO`, `TAG`, `COMMIT` of 40 hex, `REVISION`, `IMAGE`; read as text, never sourced); the rule names the allowed `sources`, the scan's `fail_on` (default `critical`), its `credentials` and no `tag`.
     Its `credentials` name the secrets socket of the executor's own device and the names of the registry token, the registry account, the signing key and the build App's key there.
   - Its credentials come only from that socket (`BUILD_CREDENTIALS_SOCKET`, `agent_runner.central.credsocket`), read once per step into memory, never from a central secret of the hub, the Vault or a GitHub secret.
     A socket that is unset, missing, of another owner or mode or does not answer, or a value missing, twice or out of form, refuses the step before anything is read, built or written (`credential_socket_unavailable`, `credential_missing`, `credential_socket_invalid`).
   - The hub needs no record for it: it starts `judge` on an executor that announces `central.builds.socket` (its socket set up and safe), else the build waits with the reason `no_socket_executor`; a branch rule still needs an executor that holds its records.
   - Before it builds, the executor checks `REPO` against the signed `sources`, `IMAGE` against the rule's image, that `TAG` resolves peeled to `COMMIT` on the source remote, that every image of `FROM`, `COPY --from`, `ADD --from`, `RUN --mount` and the frontend BuildKit v0.29.0 detects is pinned by digest or an earlier stage, and every cargo build `--locked`.
     A Dockerfile without `FROM`, that is a JSON document, whose `escape` directive is not `\`, or with `ONBUILD` or a heredoc is refused as well; its instructions and flags are read as BuildKit v0.29.0's parser reads them.
     A `SHELL` must be a JSON array of `/bin/` or `/usr/bin/` `sh`, `bash`, `ash` or `dash`, only `-e`, `-u`, `-x` (also combined) or `-o pipefail`, and `-c` last; any other is `build_conf_invalid`, since BuildKit runs a shell-form `RUN` as the `SHELL` words and its text (#1798).
     A `RUN --mount` spec is read as BuildKit's CSV (`csvvalue`, quoted fields, its keys in any case), and one BuildKit could not read is refused (`build_conf_invalid`).
     A cargo build (a command with the word `cargo` and later `build`, `install` or `b`; commands end at `&&`, `||`, `;`, `|`, `&` other than in `&>`, and a newline) must prove its lock literally (#1771).
     Its command is plain words - letters, digits, blanks and `-_./=:,+@%^`, no quote, `$`, `~`, redirection (also `&>`), backtick, glob or comment - of the form `[NAME=value ...] cargo [options] build|install|b ... --locked|--frozen ...`; the exec form takes the same words from its JSON array (read after Go's leading Unicode space, as BuildKit's `parseJSON` does).
     Anything else, also a shell or another program running cargo and an expansion such as `-j $(nproc)`, is refused as `cargo_unlocked` (#1771); an option word holding `cargo` (`env -Scargo build`) names cargo run by a wrapper (#1798).
     A command with the word `cargo` followed by any character the contract excludes counts as a cargo build, since the shell may put the subcommand together (`cargo bu''ild`, `cargo ${X:-build}`); fail closed, also one without a build such as `echo "installing cargo"` (#1806).
     It fetches the source at `COMMIT` anonymously and checks the checked-out commit (`agent_runner.central.external`).
   - The build VM runs `agent_runner.ci.build.external_command`: `--file recipe/Dockerfile` on the context `source`, `--platform linux/arm64`, the labels `org.opencontainers.image.source`, `.version` and `.revision` (`REPO`, `TAG`, `COMMIT`), then an SPDX SBOM with `syft` and a scan of it with `grype`, both pinned by version and SHA-256.
     Put into the OCI archive as blobs named by the index's annotations; the VM gets no credential.
   - After the archive checks the executor refuses an image whose user is empty, `root` or `0`, whose labels are not those values, without SBOM or scan, or with a finding of `fail_on` or above.
   - It pushes by digest, signs the digest with the signing key of the socket in the form `cosign verify --key` checks, reads the signature and the digest back and verifies them, and only then writes the revision tag `<TAG>-<sha8>-r<REVISION>`, never `latest` and never again with another digest.
     It reports the digest and the tag to the hub, which lists them in `published` of `GET /v1/platform/build-rules` and in the audit row `central_build.state`.
   - A consumer pins exactly that digest and promotes it unchanged to the next environment; nothing is built again per environment.

Tests:
- `tests/platform/hub/central/test_build_secrets.py`: the two secrets, the operator's command and the executor's refusals;
- `tests/platform/hub/central/test_build_rules.py`: the build rules, the hub's store and refusals, and the operator's command;
- `tests/platform/runner/ci/test_build.py`: the command and an older configuration;
- `test_install_builds.py`: the refusals, the warning and the strip check;
- `test_publish.py`: archive checks and the push against `agent_doubles.ci.registry`, and the build op in `test_area.py`.
- `tests/platform/runner/central/test_archive.py`: the archive channel of both ends, its refusals and a real TLS front;
- `tests/platform/runner/central/test_external.py`, `test_builds_external.py`: the external rules' checks and steps;
- `tests/platform/runner/ci/test_signing.py`: the signature and the immutable revision tag; `test_signing_registry.py` (live): the same against a local `registry:2`, verified with `cosign`;
- `tests/platform/runner/central/test_credsocket.py`: the secrets socket against a fake of the secrets repository's `serve.sh`, and every refusal;
- `tests/platform/hub/central/test_build_rules_external.py`: the format, the store and the operator's commands.
