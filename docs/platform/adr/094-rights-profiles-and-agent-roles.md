# ADR-094: Rights profiles and agent roles – work, review and release kept apart, a voluntary setting and never a precondition

Status: Accepted (2026-11-25, after a review of the draft with fresh context; its findings are worked in)
§2 amended by [ADR-912](912-orchestrator-reads-code-and-web-pages.md) (2026-12-10): a profile may list the right
`browser.input`, which the browser tools that act in a page need besides `browser.open`.
§1 amended by [ADR-1012](1012-task-handling-to-do-session-or-orchestrator.md) (2026-12-12): the computed built-in
`task_orchestrator` restricts the main session of a task whose handling is `orchestrator` only - it is computed from
the task's handling, never stored and never inherited, so that session's children may have more than it (never more
than the task's snapshot and the task owner's rights), and a child profile it names is checked against that ceiling.
§1 amended on 2027-01-02: a session whose profile may open or change a pull request may start a child with the built-in `review`, which then has the verdict its parent lacks (§1, "A reviewer below a session that writes").
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §4 - with the last steps of P7 the `summary`, the evidence and the findings of `review.verdict` and `security.report` are sealed by the guest under the session key, and the party open decision D-538-3 names for the session's events checks these fields and writes them;
the runner keeps the checks it can make on `repo`, `number`, `head_sha`, `outcome`, `run_id` and the profile (§4a).
Until then this decision holds as written.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): `merge_criteria` and `separate_duties` are rules of the repository, set by an admin of the organization and held by the hub in the clear, no longer fields of the workgroup's sealed settings.

- [KONZEPT](../KONZEPT.md): [Idee 42](../KONZEPT.md#k-idee-42), [§10 Punkt 7](../KONZEPT.md#k-10-b7), [A1](../KONZEPT.md#a-1), [E-04](../KONZEPT.md#e-04), [E-05](../KONZEPT.md#e-05), [E-11](../KONZEPT.md#e-11), [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Rights profiles and agent roles: an optional profile per task or child (operation types and read reach), enforced by hub, runner and guest, the intersection along the chain of parents, built-in roles derived from operation classes;
  review verdicts, security reports, reviews and checks, `github.merge` with formal merge criteria and separate duties as workgroup settings that default to none

Implements [Idee 42](../KONZEPT.md#k-idee-42) ("Konfigurierbare Rollen und API-Berechtigungen … Development Agents
dürfen etwa Commits/PRs beantragen, aber nicht mergen; Security Agents liefern Scans; Review Agents bewerten Nachweise;
Merge Agents prüfen formelle Freigabekriterien und beantragen einen Merge … Arbeit, Prüfung und Freigabe werden
getrennt"), [§10 Punkt 7](../KONZEPT.md#k-10-b7) ("Die Plattform prüft Aktionen deterministisch und formell, nicht
inhaltlich") and interpretation [A1](../KONZEPT.md#a-1) ("Subagenten dürfen dasselbe wie ihr Hauptagent …
Rechteprofile und Rollen (Idee 42) kommen als freiwillig einstellbare Einschränkung, nicht als Voreinstellung"),
under the rules [E-11](../KONZEPT.md#e-11) (restrictions are voluntary options, never a precondition),
[E-04](../KONZEPT.md#e-04) (agents reach everything people reach), [E-05](../KONZEPT.md#e-05) (a refusal names the
step that resolves it) and [E-19](../KONZEPT.md#e-19) (a class of errors is closed by a lasting check).
Closes the open
deviation "A1 mit Idee 26" of [part D](../KONZEPT.md#d-offen).
Builds on [ADR-088](088-full-subagents-and-limits-as-settings.md)
(full subagents), [ADR-089](089-sessions-read-like-their-human.md) (reads), [ADR-078](078-github-identities.md)
(identities) and [ADR-080](080-test-runs-as-operations.md) (`test.run`).

## Context
- A session may request every operation type its task owner may (check H2: the owner's `wg:write`); a child has the
  rights of its parent (A1, ADR-088 §1).
  There is no way to give one session less.
- The hub never reads parameters or results of an operation (zero knowledge): it sees the type, the session, the
  task, the acting human and the identity.
  Formal checks on parameters (repository, branch, head) are the runner's,
  which executes the operation and holds the GitHub tokens.
  A session sandbox offers the model only file tools and
  the platform MCP tools (`policy.py` rule 2); an operation exists only through `request_operation`, which the guest,
  then the runner, then the hub check.
  A work VM holds no credential (ADR-059; the one exception, since ADR-904 decision 3, are the vault items the owner released for that task; an SSH key so released reaches a job only as an agent connection, stage S1d).
- There is no operation to merge a pull request, to read its reviews or checks, or to record a review result.

## Decision

### 1. A rights profile is an optional restriction of one session
- A **profile** is `{name, operations, reads}`: `operations` the operation types the session may request (a closed
  list, each a type of `contracts/ops/INDEX.json`), `reads` the reach of its read tools: `all` (as the human,
  ADR-089), `workgroup` (only the session's own workgroup) or `task` (only the session's own task).
- **No profile = everything.**
  A session without a profile may request every type and read like its human, exactly
  as before this ADR (A1, E-11).
  Nothing is assigned by default, at installation, for a new organization, workgroup,
  task or child.
  No operation, read, setting or screen needs a profile; a workgroup that never sets one notices
  nothing.
- **Snapshots.**
  A profile is resolved into its operation list and reach **when it is assigned** and stored with the
  task (for its main sessions) or with a child that was started with a profile of its own (a later change or deletion
  of a definition never changes an assignment; to apply a change, assign the profile again; a type added by a later
  release is missing from an assignment until then, which fails closed).
- **Effective rights** of a session = the intersection of the task's snapshot and every snapshot along its chain of
  parents (itself included): the types all of them allow, the narrowest reach, named after the innermost snapshot.
  The hub computes it at every registration (H2b) and the runner the same way from the device state.
  A restriction a
  person sets on the task therefore applies at once to every session of the task, also to children started before
  it (review finding: "narrow, then instruct an old child").
- **A child never has more than its parent.**
  `subagent.request` takes an optional `profile` (name).
  Without it the
  child has its parent's effective rights (A1: the same rights; it stores no snapshot).
  With it the child's profile must be a subset of
  the parent's effective rights: every type in the parent's list (a parent without a profile has every type) and a
  reach no wider (`task` ⊂ `workgroup` ⊂ `all`); otherwise the request is refused `rights_denied` ("The profile
  <name> allows more than this session may do.").
  Since every session's profile is the intersection along its
  chain, a grandchild can never regain what a parent lost.
  (Since ADR-1012 §2 one exception: the computed
  `task_orchestrator` of an orchestrator task's main session binds only that session; its children are bound by the
  task's snapshot and their own chain without it.)
- **A reviewer below a session that writes** (amendment of 2027-01-02).
  Every pull request needs two reviews that its task orders, and `review` holds the one type `review.verdict` that `development` lacks.
  Under the rule above alone, a task with the profile `development` could open a pull request and never finish it.
  Since ADR-5456 such tasks exist without a person choosing the profile: a task a session captures gets the profile of that session.
  So a session whose effective profile has `subagent.request` and one of `github.create_pull_request`, `github.push` and `github.rebase` may also start a child with the built-in `review`.
  That child has the types both profiles allow, the narrower reach and, beyond its parent, `review.verdict` alone; the session that ordered it still gives no verdict itself.
  The exception looks at the effective profile of the level above, so a narrower profile set on the task later takes the verdict away again, and nothing below the reviewer regains a write.
  A profile that changes no pull request (`read_only`, `security`, `merge`, `analysis`) has no review to order and stays refused; the name `review` is reserved, so no own profile uses the exception.
  The rights are computed from the stored snapshots, so tasks that exist already have it without a change of their data.
- **Who assigns.**
  Only people (and their agents over the API, E-04) assign profiles: a writer of the workgroup sets
  or clears the profile of a task (`PUT /v1/tasks/{task}/agent-profile {profile: name|null}`); a session assigns one
  only to its own child, and only a narrower one (except the computed `task_orchestrator`, ADR-1012 §2, and the reviewer above).
  No operation lets a session change its own profile or its parent's,
  so no text in a prompt, file or tool result can widen it; the profile lives in hub rows and in the device's
  desired state, never in text the model controls.

### 2. Built-in roles and own profiles
Every operation type **and every platform MCP tool** has one **class** in `contracts/ops/classes.json` (the one
source; tests refuse a type or a tool without a class – E-19): `read` (reads GitHub or the platform), `write`
(changes a repository, an issue, the task or the platform), `run` (starts compute: work VM, test run, browser),
`delegate` (subagents), `ask` (asks a person), `scan` (`security.report`), `review` (`review.verdict`), `merge`
(`github.merge`; amended by ADR-524 §7: also `cloudflare.pages_deploy` and `cloudflare.pages_rollback`, a deployment
being a release).
A tool is allowed when its class is allowed by the profile's types: the work VM tools
(`workvm_*`) need `workvm.request`, the browser tools (`browser_*`) `browser.open` - since
[ADR-912](912-orchestrator-reads-code-and-web-pages.md) those that act in a page (click, hover, type, select, press,
evaluate, upload, download, dialog) the right `browser.input` instead, a profile entry with a class that is no
operation type (`classes.json` `rights`, valid only next to `browser.open`); the read tools are `read` and
bounded by the reach.
These tools reach the runner as `workvm.call` and `platform.query`, never as an operation, so
the runner checks them there (review finding: a `read_only` session could otherwise run commands in a work VM).
`classes.json` also flags the **head-changing** types (`github.commit`, `github.push`, `github.rebase`) used by §6.
Built-in profiles are **derived from the classes**, so a new
type falls into the roles by its class without a list being edited:

- Profile (role): `read_only`
  - Operations: `read`, `delegate`, `ask`
  - Reads: `all`
- Profile (role): `development`
  - Operations: `read`, `write`, `run`, `delegate`, `ask`
  - Reads: `all`
- Profile (role): `security`
  - Operations: `read`, `run`, `scan`, `delegate`, `ask` (scans through `test.run` kind `security`, the result through `security.report`)
  - Reads: `all`
- Profile (role): `review`
  - Operations: `read`, `review`, `run`, `delegate`, `ask`
  - Reads: `all`
- Profile (role): `merge`
  - Operations: `read`, `merge`, `delegate`, `ask`
  - Reads: `all`

- `delegate` is in every role: a child is bounded by its parent (§1), so starting one never widens anything but the verdict of a reviewer (§1).
- **Own profiles** are named definitions of an organization (`scope: org`) or of a workgroup (`scope: wg`), created,
  changed and deleted by admins of the organization (org) or writers of the workgroup (wg): `PUT/DELETE
  /v1/agent-profiles/{scope}/{scope_id}/{name}`, listed with the built-ins by `GET /v1/agent-profiles?wg={wg}` (every
  member).
  Names `[a-z][a-z0-9_-]{0,39}`; the built-in names are reserved.
  A name is resolved in the order workgroup,
  organization, built-in.
  Hub table `hub.agent_profile` (plaintext metadata: names and type lists are configuration,
  no content; audited `agent_profile.set` / `agent_profile.deleted`).

### 3. Enforced three times
- **Hub (binding), check H2b** after H2a: the type is in the session's effective operation list (`denied`
  `rights_denied`, audited like every denial); for `subagent.request` the requested child profile (the registration's
  plaintext field `child_profile`, a name) resolves in the task's workgroup, is within the parent's effective rights
  (§1) and is not the built-in `orchestrator` (only the creation of a hosted orchestrator gives it, ADR-320 §3), else
  `denied` `rights_denied`.
  The child row stores the resolved snapshot
  (`hub.session.agent_profile`) and the answer returns it (`child_profile`), so the runner starts the child with it
  without waiting for the next desired state.
  An older runner that does not send `child_profile` gives children the
  parent's rights – never more.
  The task's profile is changed under the task row lock that every registration takes,
  so a registration sees either the old or the new profile.
- **Runner** (device state section `agent_profiles`: per session of the device its effective profile
  `{name, operations, reads}` or null, and per workgroup the profiles its names resolve to): every request is checked
  right after the formal checks of its parameters, before any pre-check reaches GitHub (`rights_denied` with the sentence "This session works with the profile <name>, which does
  not allow <type>." and, for a main session, "A person can change the task's profile.", for a child "Ask the session
  that started you."), registered as `rejected` and audited; `subagent.request` checks the child profile as the hub
  does, except the refusal of the built-in `orchestrator`, which only the hub's H2b makes, and except for a session whose profile the hub marked `children_at_hub` (ADR-1012 §2; also every profile that may order a reviewer, §1), for which the runner needs only a known name; `workvm.call` and `platform.query` are refused by class and reach with the same kind of sentence.
  The runner
  stores every profile it learned (state and registration answers) and computes a child's effective rights from its
  own snapshot and its parent's; it starts no child before the decision named its snapshot.
  The `github.merge`
  executor checks the criteria and the separation (§5, §6) again right before the merge call, so a verdict
  `rejected` or a failed check that arrived while the operation waited is not missed.
- **Guest**: the session gets its profile at creation (`sessions-create` `profile`, only sent to a guest that
  announces it, `guest_features`).
  `request_operation` rejects a type outside the list locally (`rights_denied`,
  forwarded with `local_check:"rejected"` like every local refusal), `get_context` and the harness name the profile,
  its types and reach (the harness line of every session start), and the model is told to ask its parent or a person
  instead of trying a way around.
- Without a profile none of the three changes anything; the runner and the guest skip the check.
- **Older runners.**
  A runner announces the feature `agent.profiles` (ADR-060 decision 6).
  Assigning a profile to a
  task (`409 peer_outdated`, "A device of this organization runs an older runner that cannot enforce profiles;
  update it first.") is refused while an active device assigned to the organization has not announced it, because
  only the runner can check reads, work VM and browser tools.
  This concerns only people who choose profiles (E-11).
  A device that joins later with an older runner can still run such a task: the hub keeps checking the operation types
  (H2b); reads, work VM and browser tools are then unchecked until the runner is updated (stated, not gated).
- **Older runners and the extended settings.**
  An older runner refuses a `settings.workgroup` body with
  `merge_criteria`/`separate_duties` as invalid and keeps the settings it had before (never wider than those); an older
  web tab shows such settings as invalid until it is reloaded.
  Runners are updated right after the hub (§8).

### 4. New operation types
- Type: `github.list_reviews`
  - Class: read
  - Params: `{repo, number, github_identity?}`
  - Runner checks: allow-list, number ≥ 1
  - Dedupe: –
  - Result: `{number, head_sha, reviews:[{id, author, state, commit_id, submitted_at, body}], verdicts:[{verdict_id, session_id, profile, outcome, head_sha, created_at}]}` – GitHub's reviews (newest 100) and the platform verdicts of §5 the device knows for the pull request
    - Amended by the ADR-1417 addendum of 2026-12-21: the verdicts also hold every verdict of the session's task for the pull request from another device of its workgroup (`results.task_verdicts`), each once, oldest first; `truncated` says when they could not all be read.
- Type: `github.get_checks`
  - Class: read
  - Params: `{repo, ref, github_identity?}` (`ref` a sha or branch)
  - Runner checks: allow-list, ref syntax
  - Dedupe: –
  - Result: `{sha, state: success|failure|pending|none, check_runs:[{name, status, conclusion}], statuses:[{context, state}]}` – check runs and commit statuses of the commit; `state` `failure` when any finished one failed, `pending` when any is not finished, `success` when all succeeded, `none` without any
- Type: `review.verdict`
  - Class: review
  - Params: `{repo, number, head_sha, outcome: passed|rejected, summary, evidence?}`
  - Runner checks: no GitHub request: a verdict names its head and counts only on the head a merge finds; with separation a session that made, pushed or rebased `head_sha` is refused (§6)
  - Dedupe: repo, number, head_sha, session (the requesting session's ID, as `github.checkout`)
  - Result: 30 days | `{verdict_id, repo, number, head_sha, outcome, profile}`
- Type: `security.report`
  - Class: scan
  - Params: `{repo, ref, tool, passed, findings:{critical, high, medium, low, info}, run_id?, summary?}`
  - Runner checks: allow-list; `run_id` a `test.run` of this task
  - Dedupe: – (idempotency key)
  - Result: – | `{report_id, repo, ref, tool, passed, findings}` – the structured scan result of a Security session
- Type: `github.merge`
  - Class: merge
  - Params: `{repo, number, head_sha, method?: merge|squash|rebase, github_identity?}`
  - Runner checks: allow-list; open, head = `head_sha` (`merge_outdated`); the base branch not protected by the workgroup; the workgroup's merge criteria (§5) and separation (§6)
  - Dedupe: repo, number, head_sha
  - Result: 24 h | `{merged, sha, number}` – GitHub's merge with `sha` as precondition, so a head that moved is never merged

- `evidence` is a list of at most 50 `{kind: operation|test_run|security_report|url|note, ref}` (operation, run and
  report IDs, `https:` URLs, notes ≤ 1000 characters); `summary` 1–4000 characters.
  A verdict is a **platform object**: its operation record
  (type, session, task, acting human; hub) and its sealed result; the runner keeps the verdicts of its device in
  `runner.review_verdict` for the criteria.
  Readable through `get_operation`/`list_operations`, `github.list_reviews`,
  the web operations tab and `agent-platform review verdicts`.
- One verdict per session and head (dedupe; the session is part of the tag, so two sessions' verdicts on one head
  are two verdicts): a repetition is a `duplicate` of the first.
  A new head needs a new verdict.
- `github.list_reviews` lists only verdicts within the session's reach (its task for reach `task`, its workgroup
  otherwise).
- GitHub's refusals of a merge are passed on: `405` (not mergeable: GitHub's own rules, a required review, a failed
  required check) → `rights_denied` with GitHub's message; `409` (head changed) → `merge_outdated`.

### 5. Merge criteria are a workgroup setting and default to none
`settings.workgroup` gains `merge_criteria {passed_verdicts, verdict_profile, checks_green, github_approvals}` and
`separate_duties` (contract additive, all optional; defaults `0`, `review`, `false`, `0`, `false`).
The runner evaluates them in the pre-check
of `github.merge`, deterministically and formally (§10 point 7), never on content:
- `passed_verdicts` n > 0: at least n verdicts `passed` for exactly this repository, pull request and head, from n
  different sessions other than the merging one, each with profile `verdict_profile` at the time of the verdict, and
  no verdict `rejected` for this head from a session with that profile (a rejection blocks until a new head).
  Profiles
  are compared by name (a workgroup's own profile of the same name as an organization's counts alike).
  Verdicts known
  to the device count: a task's sessions run on one device and children on their parent's; combining verdicts of
  other devices is a v1 scope choice not built (the refusal says that only this device's verdicts were counted).
- `checks_green`: `github.get_checks` of the head is `success` (a repository without any check is `none` and blocks;
  the sentence says so).
  In a repository under the merge gate of agent CI the criterion reads the gate's state, which
  leaves out what an earlier definition of the base left on the head (spec 16 section 18.1 step 7).
- `github_approvals` n > 0: at least n GitHub reviews `APPROVED` on this head by distinct accounts (people's
  independent approval, review finding 7).
- A criterion not met refuses `rights_denied` with a sentence that names the criterion, what is there and what is
  missing (E-05: "1 passed verdict of a review session on this head is required, 0 found.
  Request a review.").
- **Without criteria only GitHub decides** (E-11): its branch protection, required reviews and checks apply through
  the merge call.

### 6. Separation of work, review and release
With `separate_duties: true` a session that made, pushed or rebased `head_sha` may not give a verdict on it (checked
without GitHub), and at the merge a session that made, pushed or rebased **any commit of the pull request** (the
commits GitHub lists for it, compared with the session's own `github.commit` results, `github.push` shas and the
commits its `github.rebase` wrote (result `new_sha` of a rebase that wrote commits and each sha of `written`; a result
stored before `written` was recorded names only its new head) – the head-changing types of `classes.json`, merge
commits of ADR-084 included) may neither give a verdict on its head nor merge it, and its verdicts never count for it
(`rights_denied`, "This session made, pushed or rebased a commit of this pull request; with separate duties another
session reviews and merges it.").
The runner decides from its own operation records (session ID and result sha), the same records
the hub has as rows; a refusal is registered `rejected` and audited like every refusal.
The merging session's own
verdict never counts (§5), with or without separation.

**No bypass through the default branch.**
With any merge rule set, a `github.push` onto the repository's default
branch is refused (`branch_protected`): the default branch then changes only through `github.merge`.
(A workgroup that
uses `github.merge` on `main` cannot list `main` as protected, because the merge itself writes it.)

**Limits, stated honestly.**
The separation binds the sessions that wrote, as the package asks.
One main agent without
a profile can still start a Development child, several Review children and a Merge child; the sessions are separate,
their instructions come from one parent, and a Review child may start review grandchildren of the same name.
A
workgroup that wants independent approval sets `github_approvals` (a
person's review at GitHub) or uses `human.approval`.

### 7. Workflows and visibility
- A main agent builds a chain with what exists: `subagent.request {profile: "review", …}` then `{profile: "merge"}`;
  the harness gives the recipe.
  People see the role of every session: the session rows carry `effective_profile` (the
  effective profile of §1 as the hub computes it, null without; change note of 2026-12-04,
  contracts/changes/TASK-SESSION-FACTS.md: no client walks the parents itself),
  shown in the session tree of the
  situation view and the sessions tab, and the task's profile in the task facts.
  Changed by [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (2026-12-16): no session merges, also not one with the profile `merge`; the hub refuses every session's `github.merge` and merges itself, else a person.
  Changed again by [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21): a session whose profile allows `github.merge` asks the hub's merge request of its task owner, under that person's grant; only the hub's executor merges.
- **Agents (E-04):** `agent-platform profile list|set|delete`, `task profile --task --profile|--clear`, `wg settings
  --merge-verdicts --merge-verdict-profile --merge-checks-green --separate-duties`, `review verdicts --task`;
  rows in `agent-parity.md`.

### 8. Rollout
Hub first (types, H2b, routes, columns, the device state section), then runners (pre-checks, executors, the child
profile, the section), then the golden (the guest's `profile`).
An older runner never sends the new types (`unknown_type`
locally) and ignores the section; the hub still enforces every profile on it (H2b), and its children inherit the
parent's profile at the hub.
An older guest gets no profile and refuses nothing itself; runner and hub still do.

### 9. Specification
03-api.md §§4.10, 8.3, 9 (types, H2b, `child_profile`), 05-runner.md §§12, 13 (pre-check, children, tools),
06-web.md (session tree, situation view, settings), 01-requirements.md K-42 and K-31, [KONZEPT part D](../KONZEPT.md#d-offen) (A1 with Idee 26)
and `agent-parity.md`.

## Consequences
- A workgroup can run development, review and release in separate sessions with a formal merge rule; nobody else
  notices anything.
  Since [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) the release is the hub's merge (by class or under a person's merge order) or a person's, never a session's.
- The model cannot widen its profile: no operation changes it, children are intersected, and three components check
  every request.
- Verdicts across devices are not combined (stated in the refusal); a task's sessions run on one device in v1.

## Alternatives considered
- A default profile for subagents ("less rights"): contradicts A1 and E-11 (rejected).
- Profiles evaluated by name at each request (live definitions): a change of a definition would widen running
  sessions and a child could outgrow its parent's snapshot; snapshots make "never more" checkable at one moment.
- Merge criteria checked by the hub: the hub cannot read the repository, the pull request or the head (zero knowledge).
  Changed by rule E-83 (2026-12-14) for the core repositories: the hub reads their pull requests and heads itself ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)); this ADR's checks stay as they are.
- Verdicts as GitHub reviews: they would need a GitHub account per role and are not platform objects bound to a
  session; GitHub's reviews are read and shown beside them.

## Deviation from DESIGN.md
None beyond ADR-001.
