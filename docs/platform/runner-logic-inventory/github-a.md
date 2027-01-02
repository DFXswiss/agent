# Runner logic inventory: GitHub, part A

## Modules

- `src/agent_runner/github/__init__.py` | none - empty file
- `src/agent_runner/github/a38.py` | GA-01
- `src/agent_runner/github/a38_models.py` | GA-01
- `src/agent_runner/github/a38_report.py` | GA-01
- `src/agent_runner/github/access.py` | GA-30, GA-29
- `src/agent_runner/github/actions.py` | GA-02, GA-03
- `src/agent_runner/github/app.py` | GA-04, GA-05
- `src/agent_runner/github/app_form.py` | GA-22
- `src/agent_runner/github/archives.py` | GA-06
- `src/agent_runner/github/artefacts.py` | GA-07
- `src/agent_runner/github/branch_home.py` | GA-29
- `src/agent_runner/github/branches.py` | GA-08
- `src/agent_runner/github/bundle.py` | GA-09
- `src/agent_runner/github/checkout.py` | GA-09, GA-11
- `src/agent_runner/github/client.py` | DW-02, GA-12, GA-13, GA-14, GA-15
- `src/agent_runner/github/comments.py` | GA-01
- `src/agent_runner/github/commit.py` | CT-24, GA-16, GA-17, GA-18, GA-19, GA-20, GA-21, GA-22
- `src/agent_runner/github/connect_store.py` | GA-23
- `src/agent_runner/github/connection.py` | GA-24
- `src/agent_runner/github/device_flow.py` | GA-25, GA-26, GA-27, GA-28
- `src/agent_runner/github/events.py` | GA-38
- `src/agent_runner/github/executors.py` | none - registry table only (it fixes which `github.*` types this device executes; the routing is ADR-538 P1/P4)
- `src/agent_runner/github/fork.py` | GA-29
- `src/agent_runner/github/gitdata.py` | GA-13
- `src/agent_runner/github/gitfiles.py` | none - reads files and directories by path and names the paths two trees differ in; who asks decides
- `src/agent_runner/github/gitmirror.py` | none - reads commits from the Git mirror with the hub's ticket and falls back to GitHub; the hub decides whether an operation gets a ticket (ADR-4717)
- `src/agent_runner/github/gitmirror_facts.py` | none - names the operation's repository to the hub and reads the form of the hub's answer (ADR-4717)
- `src/agent_runner/github/gitmirror_sessions.py` | none - sends a session's new commits to the Git mirror with the hub's ticket, each once per ticket; the hub decides whether and when a ticket is given (ADR-5951)
- `src/agent_runner/github/gitobj.py` | none - hashing and parsing
- `src/agent_runner/github/gitsend.py` | GA-21
- `src/agent_runner/github/gitwhole.py` | none - checks that a pack holds everything its commits reach (ADR-4717)
- `src/agent_runner/github/gitwire.py` | none - wire parsing only
- `src/agent_runner/github/heavy.py` | none - docstring only, removed
- `src/agent_runner/github/identity.py` | GA-30, GA-31, GA-32, GA-33, GA-34, GA-35, GA-36
- `src/agent_runner/github/issues.py` | GA-37, GB-17
- `src/agent_runner/github/joblogs.py` | GA-03
- `src/agent_runner/github/labeller.py` | GA-55
- `src/agent_runner/github/listing.py` | GA-46
- `src/agent_runner/github/merge.py` | DW-03, DY-01, DY-02, GA-47, GA-48, GA-49, GA-50
- `src/agent_runner/github/merge3.py` | GA-51
- `src/agent_runner/github/merge_base.py` | GA-52, GA-53, GA-54
- `src/agent_runner/github/migration_note.py` | DY-01
- `src/agent_runner/github/objects.py` | GA-13

## Items

### GA-01  A38 gate before a review comment or a local CI report is posted
- where: `src/agent_runner/github/a38.py` `check` (136), `poster_id` (122), `GuardApi` (58); `src/agent_runner/github/a38_report.py` `check`, `reasons_sync` (the same gate for a local CI report, KONZEPT E-80); `src/agent_runner/github/a38_models.py` `checked`, `verdict`, `PROVIDERS` (the model of a review record against the hub's record of the task's subagent sessions, KONZEPT E-80);
  `src/agent_runner/github/comments.py` `comment` (17)
- names: `agent_runner.github.a38:check`, `agent_runner.github.a38:poster_id`, `agent_runner.github.a38:GuardApi.paginate`, `agent_runner.github.a38:CALL_TIMEOUT_S`, `agent_runner.github.a38:MAX_PAGES`, `agent_runner.github.a38:NO_ACCOUNT`, `agent_runner.github.comments:comment`
- kind: policy-check, admit, threshold
- decides: whether a comment counts as an A38 review comment or a local CI report (`text_rules.kind`) and, if so, whether it may be posted at all, by running the guard's parser or the guard's report gate (with the report's order to Review 1) shipped with this runner; it fails closed when the posting account, the pull request, the A38 manifest or another fact cannot be read (KONZEPT E-80).
- inputs: the comment body, `a38_review`, the pull request's GitHub state read with the identity token (for a report also `.github/a38.json` of the base, the changed files, the reviews and the comments), the `agent_cli.a38_review` and `agent_cli.a38_guard` versions in this runner build, the device clock (`posted_at`).
- hub knows today: the outcome only (operation result with `a38 {run, head}` or `params_invalid`); the hub does not run the guard.
- two devices differ: two runner versions carry two guard parsers, so the same comment is posted from one device and refused from another; the Review 1 hold (ADR-655) then releases or blocks the full suite differently.
- verdict: moves
- why: the central executor that executes `github.comment` runs one guard version for the whole platform and returns the verdict; the runner carries nothing.
- adr538: P4
- risk: high

### GA-02  Which workflow run a task may re-run
- where: `src/agent_runner/github/actions.py` `rerun_check`, `_own_pull`, `rerun`; `src/agent_runner/github/rerun_facts.py` `older_hub`
- names: `agent_runner.github.actions:rerun_check`, `agent_runner.github.actions:_own_pull`, `agent_runner.github.actions:rerun`, `agent_runner.github.rerun_facts:older_hub`, `agent_runner.github.rerun_facts:NOT_OWN`, `agent_runner.github.actions:RUNNING`
- kind: admit, policy-check, fallback, local-state
- decides: that a run has finished and whether it belongs to a pull request of the session's own task, a fact on which the hub decides since ADR-3800 (check H4d), and alone towards a hub before `limits.api` 20; it looks at this device's operation records first and asks the hub's registrations only when none matches.
- inputs: `results.task_pulls` (local `runner.operation`, then the hub with `hub=True`), GitHub run and pull request, the run attempt.
- hub knows today: the inputs (the task's registered `github.create_pull_request` operations), the facts of the run and the outcome; it decides which other run passes, but takes `own` as the device names it.
- two devices differ: a task whose session moved sees a different local set; the hub fallback mostly heals this, but the order "local first" means a stale local row can admit what the hub no longer links.
- verdict: moves
- why: "run belongs to a pull request of this task" is a rights rule over the hub's own task-to-pull-request links; the hub (or the central executor with the hub's list) decides it, and the executor only posts the re-run.
- adr538: P4
- risk: medium

### GA-03  What of a failed job's log a session gets
- where: `src/agent_runner/github/actions.py` `get_job_logs` (233), `_failed` (195), constants (75-80); `src/agent_runner/github/joblogs.py` `MARKERS` (64), `Excerpt` (161), constants (38-46)
- names: `agent_runner.github.actions:RUNS_SHOWN`, `agent_runner.github.actions:JOBS_SHOWN`, `agent_runner.github.actions:STEPS_SHOWN`, `agent_runner.github.actions:TOTAL_BYTES`, `agent_runner.github.actions:MIN_BYTES`, `agent_runner.github.actions:LOG_BYTES`, `agent_runner.github.joblogs:MARKERS`, `agent_runner.github.joblogs:JOB_LINES`, `agent_runner.github.joblogs:JOB_BYTES`,
  `agent_runner.github.joblogs:TAIL_LINES`, `agent_runner.github.joblogs:EXIT_BEFORE`, `agent_runner.github.joblogs:BLOCK_AFTER`, `agent_runner.github.joblogs:Excerpt`
- kind: threshold, choose
- decides: which runs, jobs and log lines are shown (failure markers, window sizes, byte budgets, which jobs are skipped).
- inputs: GitHub's runs, jobs and log stream; constants of the runner build.
- hub knows today: nothing (result is sealed content).
- two devices differ: different excerpts for the same failed run across runner versions; a session misses the failure line on one device.
- verdict: moves
- why: result shaping of a credential operation; it runs once, centrally, in the central executor with one set of limits.
- adr538: P4
- risk: low

### GA-04  Permissions an App token is minted with, per operation type
- where: `src/agent_runner/github/app.py` `WANTED` (119), `wanted` (210), `narrowed` (224), `reads_of` (259), `brief_read` (added by PR 1681, after this revision), `scope_of` (278), `widened` (303), `reading` (294)
- names: `agent_runner.github.app:WANTED`, `agent_runner.github.app:wanted`, `agent_runner.github.app:narrowed`, `agent_runner.github.app:reads_of`, `agent_runner.github.app:brief_read`, `agent_runner.github.app:scope_of`, `agent_runner.github.app:widened`, `agent_runner.github.app:reading`, `agent_runner.github.app:EITHER`, `agent_runner.github.app:ON_PULL`, `agent_runner.github.app:ACTIONS_HEAD`
- kind: choose, policy-check
- decides: which repository and which permission set an installation token of a company App gets for an operation, and when it is widened by `workflows: write`.
- inputs: operation type and parameters, the comment kind (`text_rules.kind`), the workgroup's merge settings (`merge.gate_reads`), the installation's granted permissions, the commits between two refs.
- hub knows today: nothing (the hub is blind to the App record); it knows only the operation type.
- two devices differ: a version skew mints tokens with different rights for the same operation: a security and rights difference, or a `403` on one device only.
- verdict: moves
- why: least-privilege scoping of a credential is the credential holder's rule; the central executor decides it once.
- adr538: P4
- risk: high

### GA-05  Which installation is used, and the in-memory token and installation caches
- where: `src/agent_runner/github/app.py` `AppTokens.installation` (343), `AppTokens.first` (380), `AppTokens.every` (395), `AppTokens.grant` (407), `refusal` (461), constants (95-96)
- names: `agent_runner.github.app:AppTokens.installation`, `agent_runner.github.app:AppTokens.first`, `agent_runner.github.app:AppTokens.grant`, `agent_runner.github.app:AppTokens.forget`, `agent_runner.github.app:TOKEN_MARGIN_S`, `agent_runner.github.app:INSTALLATION_TTL_S`, `agent_runner.github.app:refusal`
- kind: choose, fallback, retry-policy, local-state, threshold
- decides: the installation of a repository (record entry, else GitHub lookup; "first" installation for a use without repository), how long installations and granted permissions are trusted (1 h), when a token is renewed (5 min before expiry), and one retry of a refused mint with fresh data.
- inputs: the App record, GitHub answers, the per-daemon cache, the device clock.
- hub knows today: nothing.
- two devices differ: each device holds its own cache, so a permission change at GitHub reaches the devices at different times (up to 1 h apart): one device writes, the other answers `repo_not_accessible`.
- verdict: moves
- why: one cache in the central executor; no runner holds App tokens.
- adr538: P4
- risk: medium

### GA-06  Repository archive of a commit and the archive size limits
- where: `src/agent_runner/github/archives.py` `plain`, constants
- names: `agent_runner.github.archives:plain`, `agent_runner.github.archives:ARCHIVE_LIMIT`, `agent_runner.github.archives:CONTENT_LIMITS`
- kind: threshold
- decides: the 512 MiB / 100 000 members refusal (`size_exceeded`); the cache on the device's disk is gone since 2026-12-26 (rule E-96).
- inputs: constants; `CHECKOUT_LIMITS` of `operations/rules.py`.
- hub knows today: the limit is a contract constant (`ops/rules.json`) the hub ships but does not enforce here.
- two devices differ: no.
- verdict: moves
- why: with P4 the central executor fetches and seals the archive.
  The size limit is a platform limit the hub should send as a parameter.
  Only the import into the VM stays on the runner.
- adr538: P4
- risk: medium

### GA-07  Build and test artefacts a commit never adds
- where: `src/agent_runner/github/artefacts.py` `artefact` (27), `untracked` (36), constants (19-24)
- names: `agent_runner.github.artefacts:artefact`, `agent_runner.github.artefacts:untracked`, `agent_runner.github.artefacts:DIRS`, `agent_runner.github.artefacts:NAMES`, `agent_runner.github.artefacts:SUFFIXES`, `agent_runner.github.artefacts:PREFIXES`
- kind: policy-check
- decides: which new workspace paths are silently left out of every commit and of the dirty check.
- inputs: path names, the parent tree; a constant list in the runner build.
- hub knows today: nothing.
- two devices differ: with different runner versions the same workspace yields different commits (a file committed on one device, dropped on another).
- verdict: moves
- why: a business rule on commit content; one list at the party that builds the commit (central executor), ideally a hub-sent rule set.
- adr538: P4
- risk: medium

### GA-08  A branch that already exists counts as created on a retry
- where: `src/agent_runner/github/branches.py` `create_branch` (54), `resolve` (36)
- names: `agent_runner.github.branches:create_branch`, `agent_runner.github.branches:resolve`, `agent_runner.github.branches:EXISTS_TEXT`
- kind: retry-policy, fallback
- decides: that `branch_exists` becomes success when this is attempt > 1 and the branch points at the resolved commit; how `from` is read (full SHA as is, short SHA, branch name); creation in the fork with a sync first.
- inputs: `ctx.attempt` (the pipeline's local attempt counter), GitHub's ref, the pre-check's `fork` data.
- hub knows today: the outcome; not the attempt count.
- two devices differ: only when an operation is retried on another device with a reset attempt counter: then a created branch is reported `branch_exists`.
- verdict: moves
- why: idempotence of a credential operation; decided by the central executor that runs it.
- adr538: P4
- risk: low

### GA-09  The default branch as the ref when none is given
- where: `src/agent_runner/github/checkout.py` `check` (67-86); `src/agent_runner/github/bundle.py` `check` (76-84)
- names: `agent_runner.github.checkout:check`, `agent_runner.github.bundle:check`, `agent_runner.github.bundle:_resolve`
- kind: fallback
- decides: that an absent `ref` means the repository's default branch, and resolves branch, tag or short SHA to one commit that becomes the dedupe field.
- inputs: `GET /repos/{r}` and `GET /commits/{ref}` with the identity token.
- hub knows today: the outcome (dedupe tag built from the resolved SHA).
- two devices differ: none beyond timing (a moving branch resolves at different moments).
- verdict: moves
- why: a default the executor applies; it goes to the central executor with the read itself.
- adr538: P4
- risk: low

### GA-10  The `public` flag of a repository, kept on the device for the test-run refusals
- where: removed on 2026-12-23 by #2265 (ADR-552, addendum) with the refusal of test runs for public repositories; was: `src/agent_runner/github/checkout.py` `check` (67-86); `src/agent_runner/github/bundle.py` `check` (86-87); `src/agent_runner/github/merge_base.py` `check` (363-366)
- names: none since #2265
- kind: measure-decide, local-state
- decides: records in the operation's pre-check data whether a repository is public; `workvm/public_ci.py` (other group) later refuses `test.run` and `agent a38 run` from this local record.
- inputs: `private` of `GET /repos/{r}` at the time of the checkout.
- hub knows today: nothing (pre-check data is device-local).
- two devices differ: a session that moved to another device, or a repository whose visibility changed, is judged from a stale or missing local fact: tests run in a work VM on one device and are refused on another (cost and policy difference).
- verdict: removed
- why: the rule it served is withdrawn (ADR-552, addendum of 2026-12-23).
- adr538: P7 (the check), P4 (the read)
- risk: high

### GA-11  Checkout facts read from the device's own operation table
- where: `src/agent_runner/github/checkout.py` `modes_kept` (95), `base_sha` (111), `keeps_modes` (89), `checkout` (189-217), `import_tar` (159), `CHANGES_REFUSALS` (156)
- names: `agent_runner.github.checkout:modes_kept`, `agent_runner.github.checkout:base_sha`, `agent_runner.github.checkout:keeps_modes`, `agent_runner.github.checkout:CHANGES_REFUSALS`, `agent_runner.github.checkout:import_tar`
- kind: local-state, fallback
- decides: the parent of a commit on a new branch (the session's latest checkout on this device), whether the workspace directory "holds git's modes", and the fallback from an import of changes to a whole-tree import when the guest refuses.
- inputs: `runner.operation` rows of the session, `guest_features` of the VM, guest refusal codes, `merge_prep` and `gittree` tables.
- hub knows today: nothing of these rows (sealed results); it knows the operations exist.
- two devices differ: after a session moves, the new device has no rows: a commit to a new branch fails `not_found`, and execute bits are treated differently (mode changes lost or invented).
- verdict: moves
- why: workspace bookkeeping belongs to the party that builds the commit.
  With P4 the guest reports the workspace state sealed and the central executor keeps base and modes per session.
  What the guest can do (keeps modes, takes changes) is a reported capability, not a local choice; only the import call stays on the runner.
- adr538: P4
- risk: medium

### GA-12  Waiting, holding or failing a GitHub request for the account's rate limit
- where: `src/agent_runner/github/client.py` `GitHubClient._gate_wait` (469), `_note_limit` (477), `_admit` (520), `_refusal` (547), `_ask` (626-674), `RateGate` (215), constants (82-84), `graphql_try` (791, ADR-1052 section 6)
- names: `agent_runner.github.client:GitHubClient.graphql_try`, `agent_runner.github.client:RATE_WAIT_MAX_S`, `agent_runner.github.client:DEFAULT_RETRY_AFTER_S`, `agent_runner.github.client:RETRY_AFTER_MAX_S`, `agent_runner.github.client:GitHubClient._gate_wait`, `agent_runner.github.client:GitHubClient._admit`, `agent_runner.github.client:GitHubClient._note_limit`,
  `agent_runner.github.client:GitHubClient._refusal`, `agent_runner.github.client:RateGate`, `agent_runner.github.client:GitHubClient.low`
- kind: admit, schedule, retry-policy, threshold, measure-decide, local-state
- decides: whether a request is sent now, waited for (up to 60 s), or failed `rate_limited` with a hold time - a GraphQL query with a REST fallback (`graphql_try`) never waits and leaves no hold time in the step's note when it fails; which failures are retryable; the lane admission of `quota.Budget.hold` (writes always, background above 30 %, reads above 5 %).
- inputs: the rate-limit headers this device saw, per-daemon budgets per account, the device clock, the caller lane (`quota.CALLER`).
- hub knows today: nothing; the budget lives in each daemon's memory (a monitoring textfile sample only).
- two devices differ: one GitHub account's quota is shared by all devices but each device budgets it alone: two devices each admit "their" 70 %, exhaust the account together, and the background reads of one (the conflict watch; the keeper until ADR-1316 P9a) starve the person's writes on another.
- verdict: moves
- why: one budget per GitHub account in the central executor (the single caller after P4); the hub decides holds from its report.
  The plain HTTP timeout stays a transport mechanic.
- adr538: P4
- risk: high

### GA-13  Answering GitHub reads from the device's cache without asking
- where: `src/agent_runner/github/client.py` `GitHubClient.request` (593-624), `_cache_key` (497), `GitHubSettings` (252)
- names: `agent_runner.github.client:GitHubClient.request`, `agent_runner.github.client:GitHubSettings.cache`, `agent_runner.github.client:GitHubSettings.flights`, `agent_runner.github.client:GitHubSettings.fresh`
- kind: local-state, threshold
- decides: when a kept answer is given again as fresh (`quota.fresh_for` windows), when it is revalidated with `If-None-Match`, and when concurrent reads are joined.
  Since 2026-12-26 (#3032) an object named by its full SHA has its own bounded shelf in memory (`quota.OBJECT_BYTES`), and a SHA GitHub named as a commit is not resolved again (`objects.commit_sha`).
  Neither has a freshness to judge, because such an object never changes.
  Since the same day (#3055) the commit graph of a repository, its trees and its refs are read over the Git protocol, and what is known answers merge bases and ancestry (`gitdata`).
  REST is the way back when the Git protocol does not answer.
- inputs: per-daemon response cache, per-repository write generation (only writes of this device end freshness), the device clock.
- hub knows today: nothing.
- two devices differ: a write on device A does not end the freshness on device B: B's merge gate or checks read can decide on a stale repository or checks answer.
- verdict: moves
- why: one cache with one write generation at the single GitHub caller (central executor).
- adr538: P4
- risk: medium

### GA-14  Refusal of outgoing text that names AI vendors or models
- where: `src/agent_runner/github/client.py` `GitHubClient.request` (578-583), `TextRefused` (173); `src/agent_runner/github/commit.py` `trailers` (685), `check` (705)
- names: `agent_runner.github.client:TextRefused`, `agent_runner.github.client:GitHubClient.request`, `agent_runner.github.commit:trailers`, `agent_runner.github.commit:COAUTHOR_NAMES_AI`
- kind: policy-check
- decides: that a write request, commit message or co-author trailer is refused before it is sent (`vendor_names.outgoing`, ADR-657).
- inputs: the request body, the word list in the runner build.
- hub knows today: nothing (text is sealed); the outcome `params_invalid`.
- two devices differ: with two word-list versions a text passes on one device and is refused on another; a text reaches GitHub that the newer rule forbids.
- verdict: moves
- why: a business rule on content; checked once at the central executor (the last hop before GitHub) with one rule version.
- adr538: P4
- risk: medium

### GA-15  GitHub endpoints and App IDs from device settings
- where: `src/agent_runner/github/client.py` `settings_for` (302), `GitHubSettings` (252)
- names: `agent_runner.github.client:settings_for`, `agent_runner.github.client:GitHubSettings`, `agent_runner.config:GITHUB_API_URL`, `agent_runner.config:GITHUB_WEB_URL`, `agent_runner.config:GITHUB_CLIENT_ID`, `agent_runner.config:GITHUB_OAUTH_CLIENT_ID`, `agent_runner.config:GITHUB_APP_SLUG`
- kind: local-state
- decides: which GitHub host a device talks to and which OAuth App / GitHub App it offers and links to.
- inputs: `AGENT_RUNNER_*` settings of each device.
- hub knows today: only the announced feature `github.device_flow`; not the values.
- two devices differ: connects go through different apps (different token reach), install links differ, or a device talks to another host.
- verdict: moves
- why: ADR-538 §6 already makes them settings of the central executor and refuses them on a runner.
- adr538: P6 (refused), P4 (moved)
- risk: medium

### GA-16  Who is author, committer and co-author of a commit, and whether it may be unsigned
- where: `src/agent_runner/github/commit.py` `commit_identity` (580), `_person` (400), `_company` (463), `_is_company` (455), `_co_authors` (554)
- names: `agent_runner.github.commit:commit_identity`, `agent_runner.github.commit:_person`, `agent_runner.github.commit:_company`, `agent_runner.github.commit:_is_company`, `agent_runner.github.commit:_co_authors`, `agent_runner.github.commit:UNSIGNED_POLICY`, `agent_runner.github.commit:COMPANY_SAME`, `agent_runner.github.commit:COMPANY_SIGNED`, `agent_runner.github.commit:NOT_INSTRUCTING`
- kind: policy-check, admit, choose
- decides: whether the named identities may be used, the company-account rules (same record, always signed, acting person as first co-author), who may be a co-author (a human who instructed the task, from prompts stored on this device), and that `signing: none` needs the workgroup setting.
- inputs: the opened identity records, the verified membership book, `acting.instructors` (local prompt rows), `request.settings.unsigned_commits`, `people.account`.
- hub knows today: the usability rule too (`agent_hub/github/identities.py` `usable_by`, `require_usable`; `operations/register.py` checks a registered `github_identity`); it stores the workgroup settings and knows who instructed a task; it does not decide author, committer or co-authors.
- two devices differ: the instructor list is device-local, so after a session moves a legitimate co-author is refused (`identity_forbidden`) or a commit gets other trailers; a rights difference on a running platform.
- verdict: moves
- why: rights and attribution are hub facts (members, instructors, settings); the hub decides who may be named and the central executor only signs what it was told.
- adr538: P4
- risk: high

### GA-17  Which record's key signs a commit, and which identity is suggested instead
- where: `src/agent_runner/github/commit.py` `account_signer` (492), `_keyed` (476), `_next_step` (627), `signing_seed` (1003)
- names: `agent_runner.github.commit:account_signer`, `agent_runner.github.commit:_keyed`, `agent_runner.github.commit:_next_step`, `agent_runner.github.commit:signing_seed`
- kind: choose, rank, fallback
- decides: picks another record of the same GitHub account whose key signs (primary first, then cached records of user, task organization, operator organization; the hub's lists only when the cache yields none), and which identity the refusal message recommends.
- inputs: the device's identity cache (`runner.github_identity_cache`), hub lists, opened record bodies, account checks.
- hub knows today: the record list and owners (not the bodies, so not which holds a key).
- two devices differ: different caches pick different signer records, or one device signs and another refuses with `identity_unavailable`.
- verdict: moves
- why: the choice needs opened records, so the central executor makes it once over the full list, not a per-device cache.
- adr538: P4
- risk: medium

### GA-18  What a commit may contain: limits, secrets, paths, protected names, modes, empty commits
- where: `src/agent_runner/github/commit.py` `new_tree` (246), `file_mode` (236), `finish` (276), `scan` (321), `_check` (718-793), constants (171-173)
- names: `agent_runner.github.commit:new_tree`, `agent_runner.github.commit:file_mode`, `agent_runner.github.commit:finish`, `agent_runner.github.commit:scan`, `agent_runner.github.commit:MAX_CHANGES`, `agent_runner.github.commit:MAX_FILE`, `agent_runner.github.commit:MAX_TOTAL`, `agent_runner.operations.rules:COMMIT_LIMITS`, `agent_runner.operations.rules:find_secret`
- kind: policy-check, threshold
- decides: which workspace files become additions, modifications or deletions (protected names and skipped paths stay), the 500 files / 10 MiB / 50 MiB limits, the secret patterns, `no_changes` versus `allow_empty`, and which mode a file gets.
- inputs: the workspace export, the parent tree, `checkout.modes_kept` (GA-11), contract constants compiled into the runner.
- hub knows today: the limits as contract constants; the outcome code.
- two devices differ: a secret pattern or limit version skew lets one device commit what another refuses (a leaked secret reaches GitHub from the older device).
- verdict: moves
- why: with P4 the central executor builds the tree from the sealed snapshot and applies one rule set; the limits should arrive as hub parameters.
- adr538: P4
- risk: high

### GA-19  The parent of a commit when the branch does not exist
- where: `src/agent_runner/github/commit.py` `_parent` (332), `_check` (718-793)
- names: `agent_runner.github.commit:_parent`, `agent_runner.github.checkout:base_sha`
- kind: fallback, local-state
- decides: takes the branch head at GitHub now (in the fork when routed), else the commit of the session's latest checkout on this device.
- inputs: GitHub ref, local `runner.operation`.
- hub knows today: the outcome (`parent_sha` is a dedupe field).
- two devices differ: see GA-11: no local checkout row after a move gives `not_found`.
- verdict: moves
- why: decided by the central executor from the base it keeps for the session.
- adr538: P4
- risk: medium

### GA-20  Refusing a commit while a prepared merge is open
- where: `src/agent_runner/github/commit.py` `_prepared` (643), `_check` (718-793), `_marked` (658)
- names: `agent_runner.github.commit:_prepared`, `agent_runner.github.commit:_marked`, `agent_runner.github.commit:MERGE_PENDING`, `agent_runner.github.commit:MERGE_NOT_PREPARED`, `agent_runner.github.commit:MERGE_MOVED`
- kind: admit, local-state, policy-check
- decides: `merge_pending` for a normal commit while a merge preparation exists, `merge_outdated` when the preparation does not match the head, and the conflict-marker check of a merge commit.
- inputs: `runner.merge_prep` rows on this device, the branch head, the snapshot.
- hub knows today: nothing.
- two devices differ: a moved session loses the preparation: a merge commit is refused, or a normal commit undoes a prepared merge that the old device would have blocked.
- verdict: moves
- why: the preparation is state of the party that merges and commits (central executor, P4); it must not live per device.
- adr538: P4
- risk: medium

### GA-21  Inline texts versus blobs when uploading a commit
- where: `src/agent_runner/github/commit.py` `_upload` (888), `inline_text` (807), `INLINE_BYTES` (210)
- names: `agent_runner.github.commit:_upload`, `agent_runner.github.commit:inline_text`, `agent_runner.github.commit:INLINE_BYTES`
- kind: choose, fallback, threshold
- decides: which files go inline into the tree request (up to 2 MiB) and the fallback to blobs when GitHub refuses or builds another tree.
  Since 2026-12-26 (#3055) the content goes with one Git push of a temporary ref first (`gitsend.held`), and over REST when that fails or GitHub does not see the tree.
- inputs: file contents, GitHub's answer.
- hub knows today: nothing.
- two devices differ: only request count against the quota; the commit is the same.
- verdict: moves
- why: an upload mechanic of the executor; moves with the executor, needs no hub decision.
- adr538: P4
- risk: low

### GA-22  Device clocks in what is written to GitHub and into records
- where: `src/agent_runner/github/commit.py` `_attributed` (1018); `src/agent_runner/github/device_flow.py` `_signing` (397), `_body` (423); `src/agent_runner/github/app_form.py` `app_jwt` (40); `src/agent_runner/github/a38.py` `check` (146)
- names: `agent_runner.github.commit:_attributed`, `agent_runner.github.device_flow:_body`, `agent_runner.github.app_form:app_jwt`, `agent_runner.github.app_form:JWT_BACK_S`, `agent_runner.github.app_form:JWT_AHEAD_S`
- kind: measure-decide
- decides: commit author and committer time, the key title's date, a record's `created_at`, the JWT validity window, the guard's `posted_at`, and the first migration ID of a restamp (GA-45): all from the device's wall clock.
- inputs: the wall clock of each device.
- hub knows today: nothing; it has its own clock.
- two devices differ: a skewed device writes commits out of order in time, mints JWTs GitHub refuses, or stamps migration IDs in the past or future.
- verdict: moves
- why: one clock (central executor, or a hub-sent time) for everything written outward.
- adr538: P4
- risk: medium

### GA-23  Into which record a new GitHub connection is stored
- where: `src/agent_runner/github/connect_store.py` `store` (205), `_carry` (118), `put_identity` (138), `_again` (57)
- names: `agent_runner.github.connect_store:store`, `agent_runner.github.connect_store:_carry`, `agent_runner.github.connect_store:put_identity`, `agent_runner.github.connect_store:_again`, `agent_runner.credentials.cache:PUT_ATTEMPTS`
- kind: choose, fallback, retry-policy
- decides: update the named record, replace the primary record (same account, or it cannot be opened on this device, or operator copy), or create a new record; whether the old signing key is carried over; the retry counts for hub writes.
- inputs: the user's primary record as this device can open it, the new account ID, hub answers.
- hub knows today: the outcome (the stored record and its version; it makes a first record primary).
- two devices differ: "cannot be opened here" depends on which `CK` epochs the device holds: one device replaces a primary record another would have kept, so a connection (and its signing key) is overwritten.
- verdict: moves
- why: the central executor (the only key holder after P5) decides; the hub could decide the slot (named, primary, new) from account IDs if they were metadata.
- adr538: P4
- risk: medium

### GA-24  Answering `github.request_connection` from the local credential body
- where: `src/agent_runner/github/connection.py` `execute` (27)
- names: `agent_runner.github.connection:execute`
- kind: local-state, retry-policy
- decides: `github_not_connected` versus the login, and that an unreachable hub is a retryable `upstream_error`.
- inputs: the owner's `github` record as this device can open it.
- hub knows today: whether a `github` record exists for the owner (not the login).
- two devices differ: a device without the owner's `CK` says "not connected" while another says connected (the same root as GA-34).
- verdict: moves
- why: answered by the central executor, or by the hub from record existence.
- adr538: P4
- risk: medium

### GA-25  Which device flow (OAuth App or GitHub App) a connect uses, and its scopes
- where: `src/agent_runner/github/device_flow.py` `flow_app` (135), `_device_flow` (335), `OAUTH_SCOPES` (130)
- names: `agent_runner.github.device_flow:flow_app`, `agent_runner.github.device_flow:OAUTH_SCOPES`, `agent_runner.github.device_flow:APPS`
- kind: choose, fallback, local-state
- decides: prefers the OAuth App when this device has its client ID, else the GitHub App; `flow_unavailable` when the asked one is not set up here; the scopes requested.
- inputs: `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_CLIENT_ID` of the device (GA-15), the request's `app`.
- hub knows today: the device's announced feature `github.device_flow`; it routes the request to a device.
- two devices differ: the same person gets a token with different reach depending on which device answered the connect.
- verdict: moves
- why: one configuration at the central executor; the hub sends the app to use.
- adr538: P4
- risk: medium

### GA-26  Who gets the operator's GitHub account
- where: `src/agent_runner/github/device_flow.py` `connect` (483-496), `_check_org` (380), `_operator_account` (318), `_connected` (467-468)
- names: `agent_runner.github.device_flow:connect`, `agent_runner.github.device_flow:_check_org`, `agent_runner.github.device_flow:_operator_account`, `agent_runner.github.operator:approved`, `agent_runner.github.operator:for_org`, `agent_runner.config:OPERATOR_GITHUB_USERS`, `agent_runner.config:OPERATOR_GITHUB_ORG`, `agent_runner.config:OPERATOR_GITHUB_TOKEN_FILE`
- kind: admit, policy-check, local-state
- decides: that a user listed in the device's `OPERATOR_GITHUB_USERS` is connected with the operator's token file instead of a device flow; that a company connect is answered only for the device's `OPERATOR_GITHUB_ORG` and only for an admin of an organization this device serves; that such a user gets no signing key.
- inputs: device settings and token file, the verified membership log on the device.
- hub knows today: that the requester is an admin (it admits such requests from admins only); not the device's operator settings.
- two devices differ: a user is handed the operator's token on one device and a device flow on another; a direct credential and rights difference.
- verdict: removed
- why: ADR-538 replaces the token file by a GitHub identity record of the operator and refuses these settings; who may use the operator's account becomes the hub's usability rule (GA-31), not a device list.
- adr538: P4 (record), P6 (settings refused)
- risk: high

### GA-27  Retry and poll schedule of the device flow
- where: `src/agent_runner/github/device_flow.py` `start` (168), `poll` (220), `_device_code` (193), constants (120-128)
- names: `agent_runner.github.device_flow:DEVICE_CODE_DELAYS`, `agent_runner.github.device_flow:UNREACHABLE_LIMIT`, `agent_runner.github.device_flow:DEFAULT_INTERVAL`, `agent_runner.github.device_flow:SLOW_DOWN_STEP`, `agent_runner.github.device_flow:MAX_INTERVAL`, `agent_runner.github.device_flow:MAX_EXPIRES`, `agent_runner.github.device_flow:start`, `agent_runner.github.device_flow:poll`
- kind: retry-policy, threshold, schedule
- decides: three attempts for the device code (2 s, 8 s), five unreachable polls in a row, the poll interval and its growth, the flow's end.
- inputs: GitHub's `interval` / `expires_in`, the request's remaining time, constants.
- hub knows today: nothing but the request's 15 minutes.
- two devices differ: cosmetic (a connect gives up earlier on one version).
- verdict: moves
- why: protocol mechanics of the party that runs the flow (central executor); no hub decision needed.
- adr538: P4
- risk: low

### GA-28  Accepting a pasted token, registering a signing key, remembering a minted token
- where: `src/agent_runner/github/device_flow.py` `_token` (362-377), `_signing` (393), `_store` (448-449), `REPO_SCOPES` (256)
- names: `agent_runner.github.device_flow:_token`, `agent_runner.github.device_flow:REPO_SCOPES`, `agent_runner.github.device_flow:_signing`, `agent_runner.github.device_flow:SIGNING_SCOPE_STATUSES`, `agent_runner.github.device_flow:_store`, `agent_runner.github.revoke:remember`
- kind: policy-check, local-state
- decides: a classic token without `repo` / `public_repo` is `scope_missing`; how a refused key registration is classified; that only the device which minted a token remembers it for revocation (`runner.github_minted`).
- inputs: GitHub's scope header and answers; the local minted table.
- hub knows today: the outcome codes.
- two devices differ: a `github disconnect` handled by another device than the minting one does not revoke the token at GitHub.
- verdict: moves
- why: ADR-538 §6 hands the `github_minted` hashes to the central executor; the scope rule goes with the flow.
- adr538: P4
- risk: medium

### GA-29  Writing through the identity's fork, creating it, and opening the pull request from it
- where: `src/agent_runner/github/fork.py` `route` (277), `pull_route` (304), `find` (218), `ensure` (343), `_ready` (330), `sync` (370), `may_push` (153), `READY_DELAYS` (59); `src/agent_runner/github/branch_home.py` `writes_here` (104), `changes_here` (134), `_place` (161), `_decided` (180)
- names: `agent_runner.github.branch_home:writes_here`, `agent_runner.github.branch_home:changes_here`, `agent_runner.github.fork:route`, `agent_runner.github.fork:pull_route`, `agent_runner.github.fork:find`, `agent_runner.github.fork:ensure`, `agent_runner.github.fork:sync`, `agent_runner.github.fork:may_push`.
  Also `agent_runner.github.fork:app_writes_itself`.
  Constants: `agent_runner.github.fork:READY_DELAYS`, `agent_runner.github.fork:KEEP`, `agent_runner.github.fork:REFUSED`
- kind: choose, fallback, retry-policy, threshold
- decides: that a write goes through a fork once the hub named no account that writes the repository.
  `branch_home.writes_here` asks `GET /v1/device/core-writer/{owner}/{name}` and carries the answer out.
  Without a decision of the hub it refuses the operation; it reads nothing at GitHub.
  Also which fork (by relation, whatever its name), whether a fork is created, how long its creation is waited for (1+2+4+8 s), that a diverged fork branch is left alone, and that `repo_read_only` is final.
  A pull request is changed with the account the hub names for it (`branch_home.changes_here`).
- inputs: `permissions` of GitHub's repository answer, the hub's answer, the token's login, the fork list, `allow_forking`.
- hub knows today: which account writes the repository and whether a branch stays in a fork (`agent_hub.pulls.device_writer`), the outcome (results name `fork`); the conflict watch knows the link.
- two devices differ: a version skew changes where a task's branch lives (repository versus fork), which splits a task's commits across two places.
- verdict: moves
- why: placement of a write is a platform decision made with the credential; the central executor decides once, and the hub should record the task's write target so every later operation follows it.
- adr538: P4
- risk: medium

### GA-30  The order in which a GitHub identity is resolved for an operation
- where: `src/agent_runner/github/identity.py` `resolve` (685), `_explicit` (418), `_default` (439), `primary` (460), `resolved` (761)
- names: `agent_runner.github.identity:resolve`, `agent_runner.github.identity:_explicit`, `agent_runner.github.identity:_default`, `agent_runner.github.identity:primary`, `agent_runner.github.identity:resolved`, `agent_runner.github.identity:Held`, `agent_runner.github.identity:_prepared`, `agent_runner.github.identity:_writer`
- kind: choose, rank, fallback, local-state
- decides: which identity acts: parameter, for a merge commit and its push the identity of the prepared merge, session choice, task choice, workgroup default, organization default, signing-first preference, own primary, operator's account; and which failures hold the operation versus fail it.
  For a `github.merge_base` whose head is in the repository itself, an own or operator's identity that may only read the repository is replaced by the signing one that writes it.
  The same holds for the merge commit of such a head and for its `github.push`.
- inputs: `runner.github_selection` and `runner.github_default` (copies of hub state from the desired state), the device's identity and credential cache, the membership book, whether records open with the keys this device holds.
- hub knows today: the choices, defaults and enablement (it is their source: `agent_hub/github/device_state.py`, `agent_hub/github/identities.py`), and the outcome (`github_identity` in the registration, `agent_hub/operations/register.py`); it cannot see whether a record opens.
- two devices differ: with different caches, key epochs or a stale desired state the same operation acts with different GitHub accounts: commits, pull requests and comments of one task under different accounts; a security and attribution difference.
- verdict: moves
- why: steps 1-5 need only hub data, so the hub resolves and sends the identity ID; the steps that need an opened record (it holds a token, signs, may write) are answered once by the central executor.
  The runner executes with the ID it is given.
- adr538: P4
- risk: high

### GA-31  Whether a person may use an identity record ("usable")
- where: `src/agent_runner/github/identity.py` `usable` (360), `usable_in` (377), `private` (354), `member` (349), `valid_body` (395), `company_app` (389), `signer_owners` (511)
- names: `agent_runner.github.identity:usable`, `agent_runner.github.identity:usable_in`, `agent_runner.github.identity:private`, `agent_runner.github.identity:valid_body`, `agent_runner.github.identity:company_app`, `agent_runner.github.identity:signer_owners`, `agent_runner.github.identity:operator_org`
- kind: policy-check, admit
- decides: own record, enabled company record of the task's organization, or the operator organization's record; nothing but the own record in a private organization (also while its log is not loaded); a person's token stored as company account never acts.
- inputs: the verified membership log on the device, `selection.enabled` (local copy), `OPERATOR_GITHUB_ORG` of the device.
- hub knows today: the hub decides the same thing too: `agent_hub/github/identities.py` `usable_by`, `choosable`, `is_private`, `is_enabled`, `require_usable`.
- two devices differ: the same rule in two code bases with two inputs (device book versus hub tables, device setting versus hub's operator organization): an identity is usable on one device and forbidden on another.
- verdict: moves
- why: the hub's rule decides.
  Only a re-check stays, and not on a runner: the check against the verified log is a zero-trust check that protects the credential from a hub that lies, and it stays with the party that opens the record (central executor), refusing loudly.
  `OPERATOR_GITHUB_ORG` must become a signed platform fact, not a device setting.
- adr538: P4
- risk: high

### GA-32  Preferring an identity whose commits are signed and that may write the repository
- where: `src/agent_runner/github/identity.py` `_preferred` (665), `keyed_writer` (606), `keyed` (521), `may_write` (556), `app_writes` (580), `own_signs` (640), `signs_for` (589), `PREFERRING` (651), `SCANS` (601)
- names: `agent_runner.github.identity:_preferred`, `agent_runner.github.identity:keyed_writer`, `agent_runner.github.identity:keyed`, `agent_runner.github.identity:may_write`, `agent_runner.github.identity:own_signs`, `agent_runner.github.identity:signs_for`, `agent_runner.github.identity:PREFERRING`
- kind: choose, rank, measure-decide
- decides: for branch-writing types, replaces the owner's primary record by the first cached record (owners in order, then by ID) that holds a key and whose token may push; cached records first, hub lists only when none qualifies.
- inputs: the device's identity cache, opened bodies, `GET /repos/{repo}` per candidate, the type list.
- hub knows today: the outcome only.
- two devices differ: "first cached record" differs per device, so a task's commits switch accounts between devices (and between a commit and its push).
- verdict: moves
- why: one ranking at the central executor over the complete list, and the result pinned for the task at the hub.
- adr538: P4
- risk: high

### GA-33  The operator's account as the last fallback
- where: `src/agent_runner/github/identity.py` `_operator` (481), `opens` (404)
- names: `agent_runner.github.identity:_operator`, `agent_runner.github.identity:opens`, `agent_runner.github.identity:OPERATOR`
- kind: fallback, choose, local-state
- decides: when nothing else resolves, acts with the newest record (header time) of the device's `OPERATOR_GITHUB_ORG` whose body is the operator's token.
- inputs: device setting, cached records of that organization, membership of the person there.
- hub knows today: the records exist; not which device has which setting.
- two devices differ: a device without the setting holds the operation, another acts with the operator's account.
- verdict: moves
- why: whether E-06's fallback applies is a platform rule the hub decides; see GA-26 and GA-31.
- adr538: P4, P6
- risk: high

### GA-34  Hold, fail or pass when no identity is usable on this device
- where: `src/agent_runner/github/identity.py` `resolve` (709-713), `waiting_helps` (294), `receives` (302), `_refreshed` (321), `available` (786), `KEY_ABSENT` (200)
- names: `agent_runner.github.identity:waiting_helps`, `agent_runner.github.identity:receives`, `agent_runner.github.identity:_refreshed`, `agent_runner.github.identity:available`, `agent_runner.github.identity:NOT_READER`, `agent_runner.github.identity:KEY_MISSING`
- kind: admit, measure-decide, local-state
- decides: `github_not_connected` (held, waits for a key or a connect) versus `identity_unavailable` (final) from whether this device can ever receive the owner's credential key; the formal check's cheap "any identity may exist here".
- inputs: this device's `cred` reader status, platform certification, local caches and tables, a forced log refresh.
- hub knows today: the wraps and readers (it stores them) and that the operation is held; not the device's judgement.
- two devices differ: the same task waits forever on one device and fails at once on another; which one depends on where the scheduler placed the session.
- verdict: removed
- why: after P4/P5 only the central executor opens credentials, so "can this device receive the key" no longer exists; what remains (the owner has no connection at all) the hub knows from record existence.
- adr538: P4, P5
- risk: high

### GA-35  The account check and its per-daemon memory
- where: `src/agent_runner/github/identity.py` `check_account` (717), `same_account` (751), `CHECKED` (164)
- names: `agent_runner.github.identity:check_account`, `agent_runner.github.identity:same_account`, `agent_runner.github.identity:CHECKED`
- kind: policy-check, local-state
- decides: that a token must name the record's account (`GET /user`, or `GET /app` for an App) and that a passed check is not repeated for the record version in this daemon.
- inputs: the opened record, GitHub's answer, an in-memory set.
- hub knows today: nothing.
- two devices differ: each device checks once on its own; a token swapped at GitHub is noticed at different times.
- verdict: moves
- why: the check itself is kept: it is a consistency check of the credential that protects against a wrong record (zero trust).
  It stays with whoever opens the record, which after P4 is the central executor and no longer a runner.
- adr538: P4
- risk: low

### GA-36  The alarm counter for a foreign identity
- where: `src/agent_runner/github/identity.py` `foreign` (266), `foreign_counts` (253)
- names: `agent_runner.github.identity:foreign`, `agent_runner.github.identity:foreign_counts`, `agent_runner.github.identity:foreign_total`
- kind: measure-decide
- decides: nothing beyond the refusal of GA-31; it counts and logs per daemon, every refusal (the exemption for `own_read` was removed with its last producer, ADR-1316 P2).
- inputs: the refusal.
- hub knows today: nothing (a device metric).
- two devices differ: the alarm is split over devices; a platform-wide rate is not visible.
- verdict: moves
- why: an alarm on a rights violation belongs to the party that decides usability (hub or central executor), reported centrally.
  Listed because unsure: mere reporting would stay, but the refusal it reports moves.
- adr538: P4
- risk: low

### GA-37  Paging and flood limits of issue lists; refusing a pull request number
- where: `src/agent_runner/github/issues.py` `list_issues` (154), `update_issue` (259-268), constants (49-53)
- names: `agent_runner.github.issues:list_issues`, `agent_runner.github.issues:SCAN_PAGES`, `agent_runner.github.issues:SCAN_PER_PAGE`, `agent_runner.github.issues:update_issue`, `agent_runner.github.issues:PULL_REQUEST`, `agent_runner.github.issues:MAX_LABELS`
- kind: threshold, policy-check, fallback
- decides: defaults (`open`, `created`, `desc`, 30), at most 10 GitHub pages per operation, what is cut, and that `update_issue` changes nothing of a pull request but its state (closes or reopens it).
- inputs: parameters, GitHub pages, constants.
- hub knows today: nothing (sealed result).
- two devices differ: result shape only.
- verdict: moves
- why: result shaping and a guard of a credential operation; central executor.
- adr538: P4
- risk: low

### GA-38  When the conflict watch runs
- where: `src/agent_runner/github/events.py` `TICK_S` (79); scheduled by `src/agent_runner/github/tasks.py` `run_watch` (the task `github_pr_watch`)
- names: `agent_runner.github.events:TICK_S`, `agent_runner.github.tasks:run_watch`
- kind: schedule, elect, local-state
- decides: a tick of the conflict watch every 120 s after the previous one ended (also the fallback of the fetches of fix orders and notices); the moved-target check that ran after it left the runner with ADR-1316 P9b.
  The branch keeper's own round and candidates (`keeper.run_once`, `candidates`, `CANDIDATES`) were removed by ADR-1316 work package P9a (pull request #1965); the pull requests watched are the hub's assignment.
- inputs: the device's clock, the events of `github.events` that start a tick early.
- hub knows today: which links each device watches (`agent_hub/contexts/watch.py` `assigned`); not the device's tick.
- two devices differ: versions differ in how often a device reads and tells.
- verdict: moves
- why: one schedule at the hub (it already assigns the watch): the hub orders a round for a pull request and session.
  ADR-538 §2 leaves "the timing of the round" on the runner; this inventory says that timing is a decision too.
- adr538: P4 (reads and merge only; the timing is none)
- risk: high

### GA-39  Whether a round may act now: session state, waiting prompts, pauses, quota
- where: removed by ADR-1316 work package P9a (pull request #1965) with the branch keeper; was: `src/agent_runner/github/keeper.py` `keep` (1128-1149), `_interrupted` (679), `_switch` (696), `_marker` (670), `_github_waiting` (1372), `_keep` (1399-1400), `_settled` (1341), `ACTIVE` (203);
  the hand-over of an obligation's instruction (`ACTIVE`, `_vm`) moved to `src/agent_runner/contexts/obligations.py` (CT-44)
- names: none since ADR-1316 P9a
- kind: admit, schedule, measure-decide, local-state
- decides: act only for `idle` / `suspended` sessions, give way to any person's prompt, never while a credit or model pause holds the session, skip while the account's budget is low or pipeline operations wait for GitHub.
- inputs: local session state, the deliverer's locks and queues, `credit.deferred`, the per-daemon quota budget (GA-12), the pipeline's waiting set.
- hub knows today: session states, prompts in flight and pauses (it is their source); not the device's quota view.
- two devices differ: priority between platform work and a person's instruction is judged from device-local queues; a device with a stale view merges under a person's turn.
- verdict: removed
- why: the keeper's round is gone (ADR-1316 P9a, decision D-4: the hub detects and instructs, the session commits); the watch's hand-over is GB-47, the obligation's CT-44.
- adr538: none
- risk: medium

### GA-40  What the keeper does with a moved base: quiet, notice, or merging and moving the branch itself
- where: removed by ADR-1316 work package P9a (pull request #1965) with the branch keeper; was: `src/agent_runner/github/keeper.py` `act` (726), `told_only` (712), `_write` (795), `_merged` (815), `workspace_is_head` (487), `signer_of` (562), `merge_commit` (583), `compute` (464), `read` (442)
- names: none since ADR-1316 P9a
- kind: choose, policy-check, admit
- decides: conflict → notice; clean without findings → nothing; findings without renames → notice; renames and a clean workspace and a signer → the keeper commits a merge, moves the branch ref and replaces the workspace; otherwise `behind`.
- inputs: the three trees, the migration check (GA-45), a fresh workspace export, `merge_prep` rows, the identity's key, the App's `workflows` permission.
- hub knows today: the outcome only as far as the conflict watch reports `clean` / `conflict`; a keeper merge reaches the hub only through GitHub.
- two devices differ: with two runner versions (for example before and after ADR-497) one device still merges every moved base and gives branches new heads that void reviews, another never does: user-visible, and it costs test runs.
- verdict: removed
- why: decision D-4 of ADR-1316: the platform makes no commit on a task's branch; the hub detects a conflict and instructs, the session merges itself (ADR-1088); gone with P9a.
- adr538: P4
- risk: high

### GA-41  For whom and with which rights a keeper round acts
- where: removed by ADR-1316 work package P9a (pull request #1965) with the branch keeper; was: `src/agent_runner/github/keeper.py` `keep` (1134-1149), `_client_data` (1105), `owner_writes` (1120), `Stand` (355), `_keep` (1409);
  the stand-in of the background reads moved to `src/agent_runner/github/stand_in.py` (`Stand`, `client_data`), used by the watch's GB-48
- names: none since ADR-1316 P9a
- kind: choose, admit, policy-check
- decides: the acting person is the author of the session's last turn while that person still writes in the workgroup; the task owner must still write there; the repository must be on the workgroup's list; a protected head branch is never touched; the identity is resolved as for a `github.push`.
- inputs: local prompt rows, the membership book, workgroup settings as loaded on the device, GA-30.
- hub knows today: members, rights, task owner, the last prompt's author; it stores the workgroup settings.
- two devices differ: a revoked writer still acts on a device whose log copy is behind; a rights difference.
- verdict: removed
- why: the keeper's round is gone with ADR-1316 P9a; the watch's choice of person and identity is GB-48.
- adr538: P4
- risk: high

### GA-42  The keeper's notices: text, once per base tip, late or dropped, resuming a suspended session
- where: removed by ADR-1316 work package P9a (pull request #1965) with the branch keeper; was: `src/agent_runner/github/keeper.py` `notify` (937), `_notice_vm` (917), `_hand_over` (1084), `notice_of` (1054), `prompt_id` (400), `_settled` (1296), `_late` (1346), `findings_told` (1226), `_untold_merge` (1380), `seen` (383), `quiet_heads` (1241), `TEXTS` (240), `NAMED_MAX` (202);
  the hand-over of an obligation's instruction (`notify`) moved to `src/agent_runner/contexts/obligations.py` (CT-44), the notice's prompt ID formula to `watch.prompt_id` (GB-49)
- names: none since ADR-1316 P9a
- kind: local-state, schedule, admit, policy-check
- decides: what a session is told and when: one notice per base tip, older conflict notices dropped, findings told once, a suspended session resumed (a VM start) for a notice, which rounds are skipped from memory (`Seen`, `quiet_heads`).
- inputs: `runner.branch_keeper` rows on this device, two in-memory maps per daemon, session state.
- hub knows today: for the conflict watch it keeps `told_*` per link (`hub.pr_link_watch`) and the notices (`hub.pr_link_notice`); the keeper's rows are unknown to it.
- two devices differ: after a session moves, the new device has no rows and tells the same conflict or findings again, or wakes a suspended session a second time (cost of a VM start and a turn).
- verdict: removed
- why: the keeper's notices are gone with ADR-1316 P9a; the watch tells a conflict (GB-46, GB-47), and the keeper's migration notice is dropped and open (ADR-1316 status of P9a).
- adr538: none (a prompt is content: P7 for its sealing)
- risk: high

### GA-43  Telling a conflict of a pull request from a fork
- where: removed with the branch keeper (ADR-1316 P9a, pull request #1965); was: `src/agent_runner/github/keeper.py` `watch` (1168), `_tell_conflict` (1189)
- names: none since ADR-1316 P9a
- kind: measure-decide, schedule
- decides: reads GitHub's `mergeable` each round and tells the conflict once per base tip; never merges into a fork.
- inputs: GitHub's pull request, local rows.
- hub knows today: the same conflict through the central watch (`agent_hub/contexts/watch.py` `report`); both write the same local row "whichever comes first".
- two devices differ: two mechanisms on possibly two devices tell the same conflict.
- verdict: removed
- why: the central watch (ADR-608) already covers it; once the hub orders the read, this second path is not needed.
- adr538: P4
- risk: medium

### GA-44  Finishing a `merging` row a stopped daemon left behind
- where: removed by ADR-1316 work package P9a (pull request #1965) with the branch keeper; was: `src/agent_runner/github/keeper.py` `_open` (1014), `_moved` (859), `opened_merge` (1003), `settle` (988), `drop` (996)
- names: none since ADR-1316 P9a
- kind: local-state, fallback
- decides: after a crash, whether the branch holds the keeper's merge (then `stale`, the session must check out again) or nothing happened (row dropped).
- inputs: the local row, GitHub's compare.
- hub knows today: nothing.
- two devices differ: if the device does not come back, the row is lost and the session is never told that its workspace is behind the branch; its next commit undoes the merge.
- verdict: removed
- why: no device merges into a branch any more (ADR-1316 P9a, D-4), so no `merging` row is left behind; an older runner's row is replaced by the watch's conflict row (GB-46).
- adr538: P4
- risk: medium

### GA-45  Renumbering and restamping a branch's migrations
- where: removed by ADR-1316 work package P9a (pull request #1965) with the branch keeper; was: `src/agent_runner/github/keeper_migrations.py` `check` (386), `_numbered_renames` (310), `_id_renames` (333), `rivals` (241), `apply` (513), `stamp` (236), constants (102-106);
  the text of `github.merge`'s refusal moved to `src/agent_runner/github/migration_note.py` (DY-01)
- names: none since ADR-1316 P9a
- kind: choose, policy-check, measure-decide, threshold
- decides: which migrations of a branch get which new number or ID (IDs from the device's clock and the other open pull requests it read), which references are rewritten, when nothing is renamed (`held`, repair branch), and what the note says.
- inputs: the trees, `.agent/migrations.json`, the open pull requests' files, the device clock (`env.wall`), `migration_numbers.assess`.
- hub knows today: the status `agent/migrations` on a pull request is computed by the same `assess` (`agent_runner.ci.migrations`); the hub itself does not pick numbers.
- two devices differ: two devices (or one with a skewed clock) give two branches the same new ID or different numbers for the same state; a duplicate migration on the base stops runner and hub from starting.
- verdict: removed
- why: the platform renames no migration of a branch any more (ADR-1316 P9a, D-4): the session renames its own (`scripts/new_migration.py`), named by the status `agent/migrations` and `github.merge`'s refusal.
- adr538: P4
- risk: high

### GA-46  The identities and co-authors `github.list_identities` shows
- where: `src/agent_runner/github/listing.py` `execute` (111), `check` (56), `_entry` (65), `MAX_ENTRIES` (53)
- names: `agent_runner.github.listing:execute`, `agent_runner.github.listing:check`, `agent_runner.github.listing:_entry`, `agent_runner.github.listing:MAX_ENTRIES`
- kind: local-state, policy-check
- decides: the list is what this device knows (its cache, the choices and defaults, hub lists read now), filtered by GA-31; `signing` per entry; co-authors are the instructors stored on this device.
- inputs: device cache, opened bodies, local prompt rows.
- hub knows today: the hub answers the same question for a person (`agent_hub/github/identities.py` `list_for`, `_choices`); not which records hold a key.
- two devices differ: a session sees different identities and co-authors than the task page shows, or than another device would list.
- verdict: moves
- why: one list from the hub (usability, instructors) joined with the central executor's "holds a key".
- adr538: P4
- risk: medium

### GA-47  The merge gate: criteria, separation of duties, verdicts, protected base
- where: `src/agent_runner/github/merge.py` `_decide` (199), `merge_check` (417), `merge` (448), `list_reviews` (177-191)
- names: `agent_runner.github.merge:_decide`, `agent_runner.github.merge:merge_check`, `agent_runner.github.merge:merge`, `agent_runner.github.merge:list_reviews`, `agent_runner.reviews.criteria:refusal`, `agent_runner.reviews.store:verdicts`, `agent_runner.reviews.store:committers`
- kind: admit, policy-check, local-state
- decides: whether a pull request may be merged: open, exact head, base not protected, the workgroup's criteria (passed verdicts, green checks, GitHub approvals) and separation of duties; using the platform verdicts and committers **this device knows**.
- inputs: workgroup settings as loaded on the device, `runner` review store (verdicts and committers per workgroup on this device), GitHub pull request, reviews, checks.
- hub knows today: the workgroup's merge settings (it stores them; I did not verify whether it reads them or they are sealed), the registered `review.verdict` and `github.merge` operations and their outcome; it does not evaluate the criteria.
- two devices differ: a verdict given by a review session on device A is unknown to the merge session on device B: the merge is refused, or a `rejected` verdict on A is not seen and B merges.
  A direct rights and release difference.
- verdict: moves
- why: release rules are the platform's core policy: the hub holds verdicts, committers and criteria and decides; the central executor reads GitHub's facts and performs the merge the hub approved.
- adr538: P4 (execution; `review.verdict` text is P7)
- risk: high

### GA-48  The agent CI merge gate from the device's own CI controller
- where: `src/agent_runner/github/merge.py` `gate_of` (373), `required_checks` (267), `green_of` (313), `earlier_of` (330), `_decide` (229-263), `AGGREGATE` (347)
- names: `agent_runner.github.merge:gate_of`, `agent_runner.github.merge:Gate`, `agent_runner.github.merge:required_checks`, `agent_runner.github.merge:green_of`, `agent_runner.github.merge:earlier_of`, `agent_runner.github.merge:AGGREGATE`, `agent_runner.ci.tasks:gated`, `agent_runner.ci.tasks:checks_login`
- kind: admit, policy-check, local-state
- decides: whether a repository's merge additionally needs green `agent/<name>` statuses of the app "DFX Agent": only when this device's home names the repository as gated, with the app login this device's CI controller named.
- inputs: files in the device's home (`ci.tasks.gated`), `.agent/ci.json` on the base, commit statuses with their creators.
- hub knows today: nothing of the gate.
- two devices differ: the gate is "off by default" per device: a merge refused on the pool device with the CI controller passes on any other device.
- verdict: moves
- why: a merge rule per repository must be one platform setting evaluated in one place (hub with the central executor's status read), never a file on one device.
- adr538: P4 (the CI controller's GitHub part)
- risk: high

### GA-49  No direct push onto the default branch when the workgroup has merge rules
- where: `src/agent_runner/github/merge.py` `guarded_push` (390)
- names: `agent_runner.github.merge:guarded_push`, `agent_runner.github.merge:DIRECT_PUSH`, `agent_runner.reviews.criteria:active`
- kind: admit, policy-check
- decides: refuses `github.push` to the repository's default branch while any merge criterion is active.
- inputs: workgroup settings on the device, GitHub's `default_branch`.
- hub knows today: the settings; the outcome.
- two devices differ: a device with stale settings lets a push bypass the merge rules.
- verdict: moves
- why: as GA-47; the hub decides, the executor carries out.
- adr538: P4
- risk: high

### GA-50  The one state of a head's checks
- where: `src/agent_runner/github/merge.py` `checks_state` (123), `checks_of` (136), constants (61-68)
- names: `agent_runner.github.merge:checks_state`, `agent_runner.github.merge:checks_of`, `agent_runner.github.merge:GOOD_CONCLUSIONS`, `agent_runner.github.merge:BAD_STATUSES`, `agent_runner.github.merge:CHECKS_SHOWN`, `agent_runner.github.merge:REVIEWS_SHOWN`, `agent_runner.github.merge:VERDICTS_SHOWN`
- kind: policy-check, threshold
- decides: which conclusions count as failure, pending or success, and that a commit with more than 1000 check runs is an invalid answer.
- inputs: GitHub's check runs and statuses.
- hub knows today: nothing.
- two devices differ: the definition feeds GA-47 and `github.get_checks`; a version skew reads the same head as green and as failed.
- verdict: moves
- why: one definition at the party that reads the checks (central executor), used by the hub's merge decision.
- adr538: P4
- risk: medium

### GA-51  The three-way merge rules
- where: `src/agent_runner/github/merge3.py` `merge_entries` (129), `_both_changed` (92), `_types` (115), `merge_text` (239), `_sync_regions` (163), `has_markers` (267), `TEXT_LIMIT` (56)
- names: `agent_runner.github.merge3:merge_entries`, `agent_runner.github.merge3:_both_changed`, `agent_runner.github.merge3:merge_text`, `agent_runner.github.merge3:_sync_regions`, `agent_runner.github.merge3:has_markers`, `agent_runner.github.merge3:TEXT_LIMIT`
- kind: choose, policy-check, threshold
- decides: which side wins without asking (modes, modify/delete, links, protected names, file against directory: the head), when a text merge is trusted (unique anchors, same result reversed), the 1 MiB text limit, what counts as a leftover marker.
- inputs: three trees and blobs.
- hub knows today: nothing.
- two devices differ: an algorithm change between runner versions makes the same merge clean on one device and conflicting on another; the keeper (GA-40) acted on it until ADR-1316 P9a; since then only the session's own operations use it (`github.merge_base`, `github.rebase` and the marker check of `github.commit`), and the watch reports GitHub's `mergeable`, never this merge.
- verdict: moves
- why: a computation, but one that decides the content of a commit; ADR-538 §4 already has the central executor merge.
  Unsure whether it is "a decision" in the owner's sense; listed because its outcome differs by device version.
- adr538: P4
- risk: medium

### GA-52  Whether a workspace may be replaced by a merge
- where: `src/agent_runner/github/merge_base.py` `check` (346), `_protect` (314), `_pushed` (305), `_pull` (125)
- names: `agent_runner.github.merge_base:check`, `agent_runner.github.merge_base:_protect`, `agent_runner.github.merge_base:_pushed`, `agent_runner.github.merge_base:_dirty`, `agent_runner.github.merge_base:MAX_PATHS_NAMED`, `agent_runner.github.merge_prep:remembered`
- kind: admit, policy-check, local-state
- decides: `merge_unsupported` (closed, fork), `branch_protected`, `up_to_date`, and `workspace_dirty` unless the export equals the head or the state the runner remembered (and its commit is pushed); `discard` skips it.
- inputs: the workspace export, the head tree, `runner.merge_prep` remembered digest on this device, `checkout.modes_kept`, workgroup settings.
- hub knows today: the outcome code.
- two devices differ: after a move the remembered digest is missing: a clean workspace is called dirty (the session is told to ask the person), or with `discard` work is replaced.
- verdict: moves
- why: the rule moves: the central executor compares the sealed export with the state it keeps per session, and protected-branch rules are the hub's. Only the export itself stays on the runner, which carries it.
- adr538: P4
- risk: medium

### GA-53  Time limit, read limits and the source of contents of a merge
- where: `src/agent_runner/github/merge_base.py` `fill` (598), `_merge` (770), `_read_blobs` (582), constants (91-97)
- names: `agent_runner.github.merge_base:LIMIT_S`, `agent_runner.github.merge_base:MAX_BLOB_READS`, `agent_runner.github.merge_base:BLOB_READS_CHEAP`, `agent_runner.github.merge_base:BLOB_PARALLEL`, `agent_runner.github.merge_base:MAX_CONFLICTS_LISTED`, `agent_runner.github.merge_base:fill`
- kind: threshold, choose
- decides: a merge fails after 600 s, after more than 1000 single reads; archives instead of blobs above 20 missing contents; 8 reads at once.
- inputs: counts, elapsed time on the device.
- hub knows today: nothing.
- two devices differ: a slow or cold device times out a merge that another completes.
- verdict: moves
- why: limits of a central computation; the time limit is policy, not physics, and should be one platform value.
- adr538: P4
- risk: low

### GA-54  Importing only the changes or the whole tree, and remembering the result as clean
- where: `src/agent_runner/github/merge_base.py` `import_merged` (534), `write_changes` (503), `merge_base` (808-829)
- names: `agent_runner.github.merge_base:import_merged`, `agent_runner.github.merge_base:write_changes`, `agent_runner.github.merge_base:load_workspace`, `agent_runner.github.merge_prep:save`, `agent_runner.github.merge_prep:remember`
- kind: fallback, local-state
- decides: tries an import of changes and falls back to replacing the whole directory when the guest refuses; stores the preparation and the clean digest on this device.
- inputs: the pre-check's export in the scratch directory, the guest's answer.
- hub knows today: nothing.
- two devices differ: the whole-tree fallback removes files the merge does not name (an older guest), the change import keeps them; the stored preparation is the local state of GA-20.
- verdict: moves
- why: the choice and the preparation move: which form is written and what is remembered as clean is decided by the central executor that produced the merge.
  Only the import call stays, because writing into its own VM is the device's job.
- adr538: P4
- risk: medium

### GA-55  Which account writes a label and the gate's dispatch: the operation's own or the company App
- where: `src/agent_runner/github/labeller.py` `labeller` (111), `company_app` (69), `may_act` (94), `may_label_of` (62), `WRITE_ROLES` (52); its callers `src/agent_runner/github/comments.py` (`always`) and `src/agent_runner/github/pull_update.py`; line numbers of `develop` 3df1f301 (#2050 added the module)
- names: `agent_runner.github.labeller:labeller`, `agent_runner.github.labeller:company_app`, `agent_runner.github.labeller:may_act`, `agent_runner.github.labeller:may_label_of`, `agent_runner.github.labeller:WRITE_ROLES`
- kind: choose, fallback, policy-check
- decides: which client writes the labels of an operation (and, with `gate`, the gate's dispatch).
  The operation's own client when it already is a company App's, else the author's account when the pre-check found it may label (one of `WRITE_ROLES`) and the caller does not ask `always`.
  Else the company App whose installation names the repository's owner and whose record the operation may act with; without one the operation fails with `upstream_error` and nothing is written.
- inputs: the operation's client, the pre-check's fact `may_label` (`precheck.repo_access`), the device's App records (`approval_gate.app_records`), the identity rules (`identity.usable_in`, `identity.opens`), the caller's `always` (`github.comment`, the owner's decision of 2026-12-22).
- hub knows today: the identity of the operation and the App records it stored; it does not know which account wrote a label (only the device's log line `by=<who>`).
- two devices differ: only between releases: a runner before #2050 writes the label with the author's account and loses it where the account may only read; the choice between author and App depends on the pre-check each device made.
- verdict: moves
- why: which account writes is the same rule as the resolution of an identity (WP-26): the hub, which holds the records and the identity rules, names the writer of a label in the operation's registration answer, and the device writes with the client it is given.
  The refusal text (`refused`) stays as the device's report of what GitHub answered.
- adr538: P4
- risk: medium

## Notes

- **Coverage.**
  All 32 files were read completely: 55 items, 8 files without an item; `labeller.py` (GA-55) was added after #2050.
- **One-word verdicts.**
  Five items carry a part that stays, named in their `why` field: GA-31 and GA-35 (a zero-trust re-check kept by the party that opens the record), GA-39 (the lock around the workspace import), GA-52 (the export), GA-54 (the import call).
  Their decision moves, so their verdict is `moves`.
- **Module list.**
  `branches.py` also uses GA-29 and GA-04; `commit.py` also uses GA-14 and GA-29.
  In `client.py` the 30 s / 300 s socket timeouts, body bounds, redirect allow-lists and pagination are transport mechanics and stay.
- **Hub versus central executor.**
  Almost every item is "P4" in ADR-538, but P4 moves the *execution* to the central executor; it does not say that the *hub* decides.
  The hub is blind (ADR-003), so I split the targets:
  - the hub decides from its own data: GA-02, GA-16, GA-26, GA-30 (steps 1-5), GA-31, GA-33, GA-38, GA-47, GA-48, GA-49;
  - the central executor decides because it needs an opened credential or content: GA-01, GA-04, GA-05, GA-12, GA-13, GA-14, GA-17, GA-18, GA-32, GA-51.
  - GA-39 to GA-45 are removed: the branch keeper left the runner with ADR-1316 work package P9a (pull request #1965, decision D-4).
- **ADR-538 leaves two decisions on the runner on purpose** (a work package must change the ADR, not only the code):
  - the timing of the round ("the runner keeps only the timing of the round", §2 and §6), since P9a the tick of the conflict watch: GA-38;
  - the conflict watch runs on "the device of the task's newest main session" (ADR-608, `agent_hub/contexts/watch.py`).
- **Device-local tables that carry decisions and are lost when a session changes device.**
  They should move together:
  - `runner.operation` as fact store (GA-11, GA-19);
  - `runner.merge_prep` and the remembered digests (GA-20, GA-52, GA-54);
  - `runner.branch_keeper`, since ADR-1316 P9a only the conflict watch's rows (GB-46);
  - the review store of verdicts and committers (GA-47);
  - prompt rows used as "instructors" (GA-16, GA-46);
  - `runner.github_minted` (GA-28);
  - in-memory only: `CHECKED`, `AppTokens`, the rate budgets and the response cache (GA-05, GA-12, GA-13, GA-35).
- **The same rule in two code bases today:**
  - usability of an identity: `agent_runner/github/identity.py` `usable` and `agent_hub/github/identities.py` `usable_by` (GA-31);
  - migration findings: `github.merge`'s refusal (`migration_note`, DY-01) and the status `agent/migrations`, with `migration_numbers` of the other github group.
- **Dependencies:**
  - GA-30, GA-31, GA-32, GA-33, GA-34 are one package (identity resolution); GA-16, GA-17 and GA-46 depend on it;
  - GA-38 is WP-28 with the conflict watch; GA-39 to GA-45 left with the keeper (ADR-1316 P9a);
  - GA-47, GA-48, GA-49, GA-50 are one package (merge rules);
  - GA-12 and GA-13 need `quota.py` (group B: lanes, `fresh_for`, `Budget.hold`), which holds the actual thresholds (30 %, 5 %, 50 %);
  - GA-01 feeds `workvm/full_suite.py` (ADR-655 hold).
- **Device settings that decide** (all refused on a stripped runner by ADR-538 §6, so "removed" there): `GITHUB_API_URL`, `GITHUB_WEB_URL`, `GITHUB_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_APP_SLUG`, `OPERATOR_GITHUB_TOKEN_FILE`, `OPERATOR_GITHUB_USERS`, `OPERATOR_GITHUB_ORG`.
  Not covered by a setting and therefore easy to miss: the per-device CI gate file read by `ci.tasks.gated` (GA-48).
- **Not verified:** whether the hub can read the workgroup settings (protected branches, merge criteria, `unsigned_commits`) or only stores them sealed; the runner loads them with `workgroup_settings.load(conn, storage_key, …)`.
  If they are sealed, GA-47/49 need them as hub-readable policy or the decision sits at the central executor.
- **Out of group but called from here** (inventory them in group B or their own group): `text_rules`, `text_gate`, `vendor_names`, `quota`, `reach`, `selection`, `people`, `operator`, `revoke`, `merge_commit`, `merge_prep`, `migration_numbers`, `watch`, `tasks`, `push`, `pulls`, `ops`, `snapshot`, `tarsafe`;
  outside github: `reviews.criteria`, `reviews.store`, `credentials.acting`, `operations.settings`, `ci.tasks`.
