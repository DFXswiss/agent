# Contributing

[REVIEW.md](REVIEW.md) is binding for every change and for every review of a change. Read it and this file at the base revision of the pull request. A pull request that changes either file does not replace that base text for the rest of its diff. The review does not change files.

- **Everything is stored centrally** ([KONZEPT E-50](docs/platform/KONZEPT.md#e-50)): everything a session needs – passwords, tokens, keys, connected accounts, subscriptions, settings – is stored on agent.dfx.swiss and available on every device of the platform without a manual step per device. Never build something that keeps it only on one device, only in one browser or only with one local agent. "Centrally" means at the central executor of the platform, never on a runner device ([KONZEPT E-62](docs/platform/KONZEPT.md#e-62), next point).
- **A runner device is only hardware** ([KONZEPT E-62](docs/platform/KONZEPT.md#e-62), [ADR-538](docs/platform/adr/538-a-runner-is-only-hardware.md)): a runner device provides Lima VMs to the platform and nothing else. It authenticates as a device, takes orders, runs VMs from the golden, reports capacity, health and metrics and carries data between the platform and its VMs without being able to read or use it. Never build anything that makes a runner device hold, store, open, renew, measure or log in a subscription or credential, run an operation with a credential, or need Claude Code or another login program on its host. Such functions belong to the central executor of the platform, never to a runner device; this applies to devices that run today as well. Scope and exceptions as in [REVIEW.md](REVIEW.md#a-runner-device-is-only-hardware-e-62) and ADR-538 §6: "runner device" means a runner device of the platform, by its role; the central executor's code is not a runner device; devices of an organization keep their functions until open decision D-538-1; the CI controller keeps the registry token of its image builds under the recorded exception of ADR-538 §6 until package P4; fixes of the functions that still exist on runner devices until the strip are allowed.
- **A device decides nothing** ([KONZEPT E-71](docs/platform/KONZEPT.md#e-71), [ADR-820](docs/platform/adr/820-a-device-decides-nothing.md)): a general rule of the owner, in the owner's words: „Die einzelnen Geräte sind eigentlich nur Runner, die sollten überhaupt keine Logik beinhalten, außer das zu tun, was der Hub ihnen vorgibt.“ The code that runs on a device - the runner (`src/agent_runner`, with the legacy modules it imports) and the guest agent (`src/agent_guest`) - measures and reports, executes what the hub sends and reports back. Never build a choice, ranking, estimate, fallback, retry policy, admission by a rule of its own, schedule, election or policy threshold into it: the hub (or, for content the hub must not read, the central executor) decides and sends the result, and where the device cannot carry it out it fails visibly. Only the physical necessities of ADR-820 §3 stay on the device. The inventory [runner-logic-inventory.md](docs/platform/runner-logic-inventory.md) lists what still decides today and the work packages that move it; `tests/platform/test_runner_decisions.py` and its allow-lists in `tests/platform/runner_decisions/` (one file per work package with its own `ceiling`) fail on every new name of the device that has the shape of a decision (a net, not a proof: the review finds the rest), and the allow-lists only shrink.
- **The hub does not delete** ([KONZEPT E-66](docs/platform/KONZEPT.md#e-66)): a general rule of the owner, in the owner's words: „der hub darf nicht löschen, das ist eine generelle regel! alle daten die der hub bekommt und irgendwie informativ nützlich sind haben ein vollständiges löschverbot!“ All data the hub receives that is informative or useful in any way is under a complete deletion ban. Never build anything that makes the hub delete such data. Where the hub deletes today, the place is an open deviation ([KONZEPT part D](docs/platform/KONZEPT.md#d-offen)) that waits for the owner's decision.
- **Calm pages** ([KONZEPT E-70](docs/platform/KONZEPT.md#e-70), [ADR-796](docs/platform/adr/796-calm-pages.md)): a rule of the owner for every page of the web client, in the owner's words: „Jede Seite soll grundsätzlich, wenn man sie aufruft, nur Daten zeigen, die leicht verständlich, übersichtlich, professionell dargestellt sind. Alles, was nicht diesem Grundsatz entspricht, wie zum Beispiel lange Listen, in denen man scrollen muss, sind als Bug zu bewerten.“ A page opens with a compact overview; the full list is shown only on request, on a sub-page with its own address; nothing is removed, and function and content do not change. Build pages from the building blocks in `web/src/ui/calm/` and keep the criteria C1–C14 ([06-web.md section 12.3c](docs/platform/spec/06-web.md#123c-calm-pages)). The guard of the volume suite checks every route; its allow-list `web/e2e/volume/calm-allow.ts` only shrinks: never add an entry, and remove a route's entry in the change that makes the route pass. What counts as a defect is in [REVIEW.md](REVIEW.md#calm-pages-e-70).
- Branch from `develop`. Never push to `develop`, `staging` or `main`.
- **Three environments, each follows its branch** ([ADR-758](docs/platform/adr/758-three-environments-each-follows-its-branch.md)): `develop` → DEV, `staging` → STG, `main` → production. A merge into one of these branches is the release of its environment; nothing and nobody starts a release after it. A change reaches `staging` and `main` only through the release pull requests `develop` -> `staging` and `staging` -> `main`, which the release automation (`.github/workflows/auto-release-pr.yaml`) opens. Never open a pull request into `staging` or `main` yourself - not on GitHub, not with `gh pr create`, not with an operation of the platform - and never merge into `main`: the owner does.
- Push the branch to this repository or to a fork of it. GitHub may hold the workflow runs of a pull request from a fork; the guard approves them as described in [docs/a38-guard.md](docs/a38-guard.md#how-fork-github-actions-are-meant-to-work).
- Open the **draft** pull request before you write any code: the first step of a task that will change this repository is the branch, one signed initial commit (an empty commit is allowed), the push and the draft pull request ([docs/pull-request-lifecycle.md](docs/pull-request-lifecycle.md), "Draft publication"). A task that already holds written files without a draft opens it immediately, as the next rule says for a commit.
- As soon as the first signed task commit exists, push and open a **draft** pull request immediately ([docs/pull-request-lifecycle.md](docs/pull-request-lifecycle.md)). Stay draft until **Ready for review** (below). A human merges; only then is the pull request completed.
- Sign commits with the GitHub identity that owns the commits.
- Public repository: English for commits and comments. The visible pull-request summary is an `EN:` block, optionally followed by a labeled `DE:` block.
- Do not name private repositories, internal hostnames, or internal infrastructure.
- Add or update tests in the same change.
- The static script runs `pytest` on the exact clean signed final head before Ready for review. Model lanes never execute tests themselves. Tests need PostgreSQL (`AGENT_TEST_PG` or a local `initdb`). Full pytest is not a gate for the first draft publication.
- Pytest (or any green local suite) is a **check**, not Ready for review and not completion.
- **Pull request CI on GitHub** ([ADR-823](docs/platform/adr/823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md), owner decisions of 2026-12-08; [ADR-854](docs/platform/adr/854-only-lean-checks-run-automatically.md), owner decision of 2026-12-09; [ADR-863](docs/platform/adr/863-heavy-suites-only-by-manual-start.md), owner decision of 2026-12-09, corrected the same day). Reviews run at once; they do not depend on the tests. **CI start rule** ([ADR-889](docs/platform/adr/889-one-ci-start-rule.md), owner decision of 2026-12-10, also for the platform checks `agent/<name>` of agent.dfx.swiss): (1) a draft without the label `ci` starts no CI job; (2) the label `ci` (draft or not) starts only the light checks; (3) a pull request that is not a draft starts only the light checks (on a new commit, reopen or label); leaving draft starts nothing - the shared rule: the light checks of a draft come from the label `ci`, and where a guard marks Ready with a GitHub App token a run started by its Ready would return Triage and fork pull requests to draft without end; this repository's guard uses `GITHUB_TOKEN`, whose events start no run (ADR-889); (4) heavy suites never start automatically, only by hand (see "Heavy test suites (manual start only)" below); (5) a newer commit cancels the CI of the older one at once. Pure control workflows are exempt from (1) by the owner's decision: `a38-pr-event` (the A38 signal), through it the guard `a38-guard`, `platform-release-source` and `auto-release-pr` also run on a draft without `ci`, for a few seconds, because they carry the pull request lifecycle and the release steps and build, lint and test nothing; `tests/platform/test_ci_start_rule.py` pins their triggers and jobs, and a new control workflow needs the owner's decision (ADR-889, "Control workflows are exempt from rule 1"). The light checks are `platform-static` (lint, format, types; its paths) and the small required check `platform-pr-check`; a pull request becomes ready on them alone. The flow of a draft: defect-free Review 1 comment, then the label `ci`, then the light checks, then the guard marks it ready, and it stays ready. A draft marked ready without `ci` gets no run: its newest light run stays the skipped draft run (see item 6 of "Ready for review" for the write hold). Any label event re-runs the light checks of a pull request that is not a draft or carries `ci` (never a heavy suite): a run skipped for a label would become the newest suite and hide a red run from branch protection, so the light jobs have no label clause. Never set a label to start a heavy suite; start one by hand only when a person asks for it.
- **Merge** needs every check of the head green - none failed, cancelled or missing - and a Review 2 without blocking defects. A heavy suite that did not run is no missing check: it runs only by hand.
- **A test or a review you started yourself runs to the end.** This is a rule of an agent's own local work, not of the GitHub CI above: a test run, a suite, a review lane or a review subagent that an agent starts in its session, its work VM or with `test.run` is not cancelled because new commits arrived or because it takes long; its result is recorded and used, also for an older head. Only the agent that started it, or a person, may decide to stop it.
- **A moved target branch is never a reason to wait.** `develop` moves all the time. A moved target branch is never a reason to wait, to pause, to go idle, to defer tests or reviews, or to leave work unfinished. Merge the target into your branch only when GitHub reports a conflict for your pull request, when the platform names a migration number your branch must change, or when the owner orders it. "Final state", "final head" and "final head of the change" always mean the state of your own change: your planned commits are made and the review findings are fixed, whatever the target branch does.
- **Migrations** (`.agent/migrations.json` names the series; [ADR-386](docs/platform/adr/386-migration-numbers-of-parallel-pull-requests.md), [ADR-504](docs/platform/adr/504-migration-ids-instead-of-numbers.md)). A migration on `develop` is never edited, renamed or removed; a change is a new migration. Refer to a migration everywhere by its full stem. A numbered series takes the next free number `NNNN_<name>.sql`. A series that `.agent/migration-ids.json` names takes an ID: create the file with `python scripts/new_migration.py <series> <name> --purpose "<one line>"` (the UTC time in 14 digits) and name a migration it builds on in a header line `-- requires: <stem>`. The status `agent/migrations` and the branch keeper name what to change; `--convert` and `--restamp` rename only your branch's own migrations. A duplicate that reached `develop` is repaired by moving only migrations no release shipped (`released.txt` of the series lists the shipped ones; `--restamp <file>... --repair`); the pull request names the duplicate, the release commits it compared with and the dependencies of the moved files.

## The frontend shows what the database holds

Owner rule of 2026-12-10, binding for `web/`, `native/` and the hub routes they read: "Das Frontend zeigt an, was in der Datenbank steht. Punkt. Nichts anderes. Wenn das heute nicht der Fall ist, dann ist das ein Bug."

- Every value a page shows comes from the hub's answer, and the hub reads it from the database at request time. The hub answers from no in-memory copy that can differ from the database.
- The client computes no figure, total, count or state of its own, keeps no copy of a hub answer across loads (no module-level or `WeakMap` cache, no "kept answer" reused by version), and reloads everything it shows with the data, also what it loaded once before.
- The client never changes what the hub counts: no query parameter carries a verdict, a count or what the client could open or load. The hub decides such states itself from stored data.
- Decrypting a stored end-to-end-encrypted field to display it is showing what the database holds and stays allowed; a record the client cannot decrypt is a matter of its display only. The encryption design is never weakened for this rule: a case that only a change of what is stored sealed could fix is named in the pull request for the owner to decide.
- Reviews refuse a change that breaks the rule. `web/tests/core/database-truth.test.ts` fails on a module-level cache of hub answers in `web/src/core`; extend it when a new form appears.

## Complete test coverage is mandatory

This rule is binding for every pull request and every contributor. It takes precedence over any softer wording elsewhere in this repository's documentation. No deviation from it can be declared or granted.

### Every function is fully covered

Every function must be fully covered by tests: every line and every branch. A function without complete tests is not done.

### Changing a function means covering it

If you change an existing function that is not yet fully covered, you cover it completely in the same pull request. "It was untested before" is not an excuse; touching it makes you responsible for it.

### 100 % is the goal, and everyone works towards it

Complete test coverage is the goal of this repository. Every pull request helps to reach 100 %. Excuses for not having raised the coverage of an element you changed are not accepted.

### What 100 % means

100 % test coverage means that what a user and a paired device do — running a CLI command, calling a dashboard endpoint, syncing with the hub, running a lane, posting a review — is completely exercised by tests through the real code path. For these tests:

- A **real PostgreSQL** runs inside the test (`AGENT_TEST_PG` or a local `initdb`). The store is never replaced by a fake.
- The tests are **self-contained**. They do not call GitHub, a model provider, the hub, or any other deployed service.
- **All external services are fully mocked**: GitHub, model and subscription providers, the hub, and every other outbound integration. Every response form a service is known to return (success, each error, each empty or partial shape) is simulated and exercised by a test. Fixtures contain no personal data and no secrets.
- A test that replaces the function it claims to cover is not coverage of that function.

### The coverage floor

CI measures line and branch coverage of `src/agent_cli` with `coverage` on every manual run of `.github/workflows/test.yml` (ADR-863: the suite runs only on an explicit manual start; settings under `[tool.coverage]` in `pyproject.toml`). A pull request that changes a file of the legacy side has the suite run by hand before it is merged when it can change the coverage; a pull request that changes only platform areas of ADR-001 leaves the legacy code and its coverage as they are. Runs of the same code have measured totals 0.01 apart (86.18 and 86.19), so the floor keeps a margin of 0.1: the floor value of a measured total is that total minus 0.1, rounded down to one decimal. `fail_under` holds that floor value. A pull request never lowers it. A pull request whose floor value is above `fail_under` raises `fail_under` to it in the same change.

Tests marked `timing` assert wall-clock bounds. Coverage tracing slows the measured code, so CI runs them in a separate step without it. Run the same measurement locally with:

```sh
coverage erase && coverage run -m pytest -m "not timing" && coverage combine && coverage report
pytest -m timing
```

## Heavy test suites (manual start only)

Only light checks run automatically ([ADR-889](docs/platform/adr/889-one-ci-start-rule.md), the CI start rule above): `platform-static` and `platform-pr-check`, on a pull request only while it is not a draft or carries the label `ci`. Light means format, lint, types, build and unit tests without a service, database, browser or Docker build, normally under about five minutes; everything else is heavy, and borderline is heavy. Every heavy suite runs only on an explicit manual start, on any branch: `gh workflow run <workflow> --ref <branch>`, or on GitHub Actions -> the workflow -> Run workflow -> the branch. No pull request event, label, ready for review, Review 1 comment, push or schedule starts one, and an agent starts one only when a person asks for it. `tests/platform/test_ci_start_rule.py` enforces the rule for every workflow.

The platform checks of `.agent/ci.json` follow the same rule: `static` is light and starts by itself; `platform`, `legacy` and `web` are heavy and start only through the platform command, a comment on the pull request by an account with write access, given by a person or on a person's explicit order:

```text
/agent-ci run <40-hex head sha> [<check> ...]
```

It starts the named checks (without names: every heavy check) for exactly that head; a heavy check then still waits for the defect-free Review 1 comment of the head. The runbook `docs/platform/runbooks/ci-controller.md` describes it.

| Suite | What it is | Start by hand |
| --- | --- | --- |
| `test` | The legacy suite (`src/agent_cli`, `src/agent_core`) in four shards with PostgreSQL and line and branch coverage, the `timing` tests, and the job `pytest` with the coverage floor. | `gh workflow run test.yml --ref <branch>` (Actions -> test -> Run workflow) |
| `platform-runner` | The platform suite (`tests/platform`) in twenty-eight shards with PostgreSQL, Chromium and the OPAQUE binding, the Linux guest tests (`platform-guest-linux`) and the job `combine` with the 100 % gate. | `gh workflow run platform-runner.yml --ref <branch>` (Actions -> platform-runner -> Run workflow) |
| `platform-guest-linux` | The Linux-only guest tests (Landlock, systemd, nftables, cgroup v2) as root; also part of `platform-runner`. | `gh workflow run platform-guest-linux.yml --ref <branch>` (Actions -> platform-guest-linux -> Run workflow) |
| `platform-web` | The web client's release checks, lint, types, Vitest with its coverage thresholds and the build (4 to 7 minutes, so heavy). | `gh workflow run platform-web.yml --ref <branch>` (Actions -> platform-web -> Run workflow) |
| `platform-web-e2e` | The Playwright suite of the web client against the real hub with the merged browser coverage gate (up to 90 minutes). | `gh workflow run platform-web-e2e.yml --ref <branch>` (Actions -> platform-web-e2e -> Run workflow) |

## Local CI report (A38)

Pull requests in this repository follow the A38 process defined in
[docs/a38.md](docs/a38.md) and the guard guide
[docs/a38-guard.md](docs/a38-guard.md): the author posts a complete local CI
report for the current head and a review record as separate comments, and the
guard workflow owns leaving draft. The configuration is
[`.github/a38.json`](.github/a38.json) and
[`.github/pr-guard.json`](.github/pr-guard.json). Bootstrap of this policy
follows the approval path in the standard.

## Ready for review

The static script starts all implementation and review lanes, including each
implementation pass that addresses findings. Model lanes never launch subagents
or other lanes and never interact with GitHub. All GitHub reads and writes are
script operations. See [DESIGN.md §§19.1–19.7](DESIGN.md#191-responsibility-split)
for the responsibility split and the required assignment workflow.

CI waiting and all other monitoring belong to the script. A model must not
start a monitor or poll for progress; it returns its result or blocker when its
work is exhausted. The script detects events and informs a lane when useful.

New integrations must preserve the unconfigured (`NULL`) installation default
for accounts, roles, and selections. Configuration is explicit; there is no
fallback identity or fixed account/role count. See DESIGN.md §19.8.

A draft plus local tests is not done. Do not claim the pull request is finished, done, or completed at that point — including after leave-draft. Draft timing and CI ownership while the draft is open are defined in [docs/pull-request-lifecycle.md](docs/pull-request-lifecycle.md).

Ready for review requires all of:

1. Signed commits on a branch in this repository or a fork of it, based on `develop`.
2. The first review run is required. A later commit keeps that review when the current head still contains the reviewed commit, that commit is after the pull request base, and every file changed between it and the current head ends with `.md`. Quality/conformance reads this file and `REVIEW.md` first. The session that authored the diff does not sit those reviews. Two review runs are required. One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch. A missing file, a missing key, or an empty list keeps two reviews required. An entry that exists only on the pull request head does not count.
3. Model slot `second` runs only if both dimensions of model slot `first` are approved. The provider behind each slot is the `models` value pinned on the task; the device's `ai-accounts.json` supplies the default when the task is created. To run a slot with another provider, change the pin with `agent task models --id <uuid> --slot first|second|implementer --vendor <provider> --reason "<why>"`. The change is recorded on the task and applies to later agent rows of that slot, and for a review slot (`first`, `second`) also to later gate rows; rows already recorded keep their vendor. For a PR reviewer that cannot run, the order is `agent agent finish --id <reviewer-uuid> --verdict unavailable` for its row, then `agent gate record --verdict unavailable`, then `agent close-step --status unavailable` for the matching gate key, and then the pin change; do not record `approved`. For an implementer that cannot run, the order is `agent agent finish --id <implementer-uuid> --verdict blocked` for its row (the task becomes `failed`), then the implementer pin change with `agent task models`, then `agent round start`. Never record a gate for a provider the task does not pin; do not substitute another vendor until the pin is changed, and never substitute silently or automatically. `agent task models` refuses `done`, `merged` and `superseded` tasks, and coordinator tasks.
4. Zero findings only after an explicit complete pass. Empty, partial, timeout, or unavailable output is not zero findings. Iterate until the first review run is approved. A later commit keeps that review when the current head still contains the reviewed commit, that commit is after the pull request base, and every file changed between it and the current head ends with `.md`. Two review runs are required. The first review run is required, and so is the second. One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch. A missing file, a missing key, or an empty list keeps two reviews required. An entry that exists only on the pull request head does not count.
5. Inner implement/review rounds (`review-loop`) are not the PR reviews (`pr-review`).
6. CI green on **this** head. This public repository uses GitHub Actions. `skipped` and `cancelled` are not green unless the workflow documents that skip. A light check (`platform-static`, `platform-pr-check`) skipped on a draft without the label `ci` is not green: it means CI did not run (ADR-889), and the head needs the label `ci`, which starts a real run. Leaving draft starts no run (the light workflows have no `ready_for_review` type; the shared CI start rule, ADR-889): the light checks of a draft come from the label `ci`. So set `ci` before a draft leaves draft. One marked ready by hand without `ci` keeps its skipped draft run as the newest light run. The guard returns it to draft only when no write hold applies; once it is back in draft, a pushed commit gives only another skipped run, which the guard does not accept, so only the label `ci` gets it out. When the author has write, or a write collaborator (a GitHub `User` with `write`, `maintain` or `admin`) marked it ready, the guard holds Ready through red or missing CI (`write_ready_reason` "author has write" / "ready by write collaborator", `src/agent_cli/pr_lifecycle.py`, ADR-889), and GitHub's branch protection counts the skipped job as passed. Therefore: before merging, someone sets `ci` (or pushes a commit while the pull request is not a draft), so the light checks have a real `success` run on the head; a pull request held Ready whose newest light checks are skipped must not be merged. This holds for the release pull requests too (drafts of `auto-release-pr.yaml`, e.g. #880, #881): while one is a draft, its `pull_request` run ends `skipped` and, being newer than the push run of the same commit, is the check GitHub counts - no evidence. The guard does not act on release pull requests at all (`.github/pr-guard.json` excludes `staging` and `main`), so a release pull request gets the label `ci`, which starts the real run that decides the merge, instead of being marked Ready. The heavy suites run only by hand and are no check of the pull request. A verified author A38 report on this head may treat a matching required check that concluded `skipped` or `neutral` as green; `cancelled` and failed still block. The local-CI comment schema for **private** product repositories is defined in [docs/local-ci-v1.md](docs/local-ci-v1.md) and verified by `agent local-ci verify`.
7. Stay draft until both review runs are valid for this head and CI above is green on this head. Two review runs are required. The first review run is required, and so is the second. One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch. A missing file, a missing key, or an empty list keeps two reviews required. An entry that exists only on the pull request head does not count. Then one comment whose lanes are the first review run, and a later comment whose lanes are the second review run. That first comment stays valid for a later commit that still contains its head when that head is after the pull request base and every file changed between it and the current head ends with `.md`. Then mark the GitHub pull request ready for review (`isDraft=false`). When spine and pr-review are attached, `agent allow --action pr-ready` only checks task state (`pushing` or `pr-review`); it is not the leave-draft verdict. Do not mark ready if it denies. Ready for review is still not merge and not completion.
8. A human merges, only with every check of the head green and a Review 2 without blocking defects (**Merge** above). Claim pull-request completion only after that merge is verified. When spine is attached, `agent allow --action task-done` still needs the workflow checklist and both summary sentences; that ledger state is not proof of pull-request completion.

The AI inserts `pr.open` / `comment.post`; a rejected review gate inserts `review.post`. `agent github pending` performs GitHub HTTP. A retry reuses the existing draft.

## Pull request text

Title: the first eight characters of the session id, then ` - `, then the title.

Visible summary: at most four sentences of English, then at most four sentences of German, labeled `EN:` / `DE:` on their own lines. Details go in `<details>`.

After the summary the sections `Production impact` and `Depends on` may be visible, each once and at most six sentences or lines (ADR-702).

Commit messages: a short English sentence ending with a period. No session-id prefix on commits. No force-push except rebasing an unmerged feature branch onto its current base. Do not squash the feature branch.

## Work of other sessions

Many sessions work in this repository at the same time. Read another session's branch, pull request, or workspace only to diagnose. Do not commit to, push, rebase, or close it, and do not change its task state, even to unblock it; report the blocker to its owner instead. The only exception is work a person or a coordinator order explicitly assigns for that pull request, such as a [conflicts mandate](docs/conflict-mandate.md).

## Python versions

The package supports Python 3.11 and later (`requires-python` in `pyproject.toml`); CI runs 3.12. Code must behave the same on every supported version. `Path.exists()` raises some `OSError`s up to Python 3.13 (for example a name that is too long) but returns `False` for every `OSError` from 3.14 on. Do not use it to tell a missing path from an unreadable one: call `stat()` and handle `FileNotFoundError` separately from other `OSError`s.

## Legacy hub `agent_core` (former repository agent-core)

The legacy hub `agent_core` came with the former repository `DFXswiss/agent-core`, which was merged into this one
(every file kept its path). Its own rules continue to apply to it:

- Team membership changes belong in `teams.yaml` and go through a pull request.
- Its tests (`tests/test_*.py` of agent-core origin, listed in `tests/conftest.py`) need `AGENT_CORE_TEST_POSTGRES`.

### Dashboard lists (newest first)

Every list on the website, and every array of rows in `GET /api/state`, is **newest first**. Newest means the latest change, not insertion order and not alphabetical id.

- Store tables (`session`, `task`, `pings`, and the other replica keys in `/api/state`): `row_replica.updated_at` descending, then `row_id` descending.
- Devices: `created_at` descending, then `id` descending.

The website renders `/api/state` in that order. A filter must keep relative order. Do not append a new row at the bottom.

There are three documented exceptions:

- `GET /api/session-timeline?id=<id>` is a log and is therefore oldest first, with ties ordered by row id and then table name; tool calls within a lane run keep producer order because they are the log of that run.
- The owned-agents list (`GET /auth/me` `owned_agents` and the dashboard **Agents** section) follows the roster in `teams.yaml`, sorted by login, because roster entries carry no change time. The pair page's login selector lists the signed-in login first, then the same owned-agents list.
- The signed-in user's team names (`GET /auth/me` `teams`) are sorted by name, because roster entries carry no change time.
