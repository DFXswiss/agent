# ADR-695: Auto-merge per task and per pull request; people merge only the releases

Status: Accepted (2026-12-11; the owner took the decisions of §9 as proposed, built as §10 says)
Amended by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (2026-12-15, rule E-88): "the hub decides and the watching device carries the merge out" (§5, §10) becomes "the hub decides and merges itself"; the facts are read on the hub (work package P5), and the hub merges itself once it holds a write credential (P6; the owner decided D-1 for it on 2026-12-18, ADR-1660).
The condition `criteria` is checked right before the merge call, by the pre-merge check under the merge lock (decision D-7 of ADR-1316).
Status of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device merges and no check under the merge lock judges an auto-merge any more; the hub's merge executor merges and applies the kept constraints (status at the end of §10).
Amended by [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) (2026-12-17, the owner's decision): the user's hosted orchestrator sets a pull request's auto-merge for its user like the user (§1); every other session may only set `off`.
Amended by [ADR-1471](1471-a-merge-queue-on-develop.md) (2026-12-17, section 3): a `merge_queue` rule active on the base allows no merge method, so the hub orders no direct merge there.
Status of 2026-12-21 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), WP-29c): the review rule and the light-check rule of `github.merge` (the addenda of 2026-12-14 and 2026-12-15) are no check of the runner's pre-check any more; the hub's merge executor judges them on exactly the pinned head and refuses with its own reasons (`review1`, `review2`, `checks`, ...).
The device codes `review_rule=<code>` (`review_head_mismatch`, `review2_missing`, ...) and `checks_rule=<code>` remain only for the device's auto-merge attempt until #1938 (WP-29a) and for runners of version 6 or of version 7 before WP-29c.
Changed by [ADR-1939](1939-the-hub-decides-and-writes-ready.md) (2026-12-21, WP-29b of ADR-1932): the Ready step of §10 point 8 is the hub's own write - it decides Ready from its own facts and its writer marks the draft ready -, and no device is ordered, except - where the hub cannot write for the organization - a runner of version 7 or later without `ready.hub`.
Amended by ADR-1932 (#2104): a runner below 7 or of an unknown version gets no `ready` order.
Amended on 2026-12-22 by pull request #2083 (§10 point 9): the hub also decides a finished link itself, without a device's report.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md), for sections 3 and 4: the conditions hold the hub's own merges and those a session asks for.
What stays with a person, a protected path, a fork or a release, the person merges on the platform too, through their own GitHub account and past each open condition they name; an `off` of a link is one of them.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the switch and the merge account of auto-merge and the criteria it applies belong to the repository, no longer to the workgroup.
Auto-merge takes only pull requests of repositories assigned to the link's workgroup.
The setting per task stays, and a pull request has one setting in place of one per link, where "off" on any link today becomes "off" of the pull request.
Amended on 2026-12-31 by [ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md), for sections 3 and 4: `rules_mixed` and `rules_release` are two more conditions, and no class, order, setting or merge owner lifts them; the release of rules documents lifts `not_admin` and `not_eligible` for exactly its head.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-59](../KONZEPT.md#e-59), [E-32](../KONZEPT.md#e-32), [E-11](../KONZEPT.md#e-11), [E-05](../KONZEPT.md#e-05), [A2](../KONZEPT.md#a-2)
- Deviates from DESIGN.md: yes (§2, §16, §19, §19.1, §19.5, §19.6, §19.7, §20, §21.1, §21.5, §21.6, §25.18)
- Summary: A person switches auto-merge on for a task (working mode `auto_merge`) or for one pull request (on, off or as the task; the pull request wins).
  A platform driver, not a model, then merges such a pull request with `github.merge` at exactly its current head once every condition of §3 holds on that head, and only into an allowed base such as `develop`.
  It never merges into a release branch (`staging`, `main`) and never a change of the merge gate itself: people watch the releases and merge the release pull requests by hand.
  Since the owner decision of 2026-12-14 ("Owner decision of 2026-12-14: merge by default" below) no person switches it on: the hub merges every finished pull request into `develop` by itself, and a link set `off` is the opt-out.
  Since the rule of 2026-12-15 ([ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md), addendum below) only a head in a class that changes nothing in production; a person merges every other one.
  Since [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (2026-12-16) a pull request a person's merge order covers needs no class, and no session merges.
  Since [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21) an authorized session asks the hub's executor for a merge as its person; the device never merges.

The owner, 2026-12-05: "ich will das konzept ändern, in agent soll mann bei einem task bzw bei einem pr definieren können
dass er automatisch gemerged wird wenn bestimmte bedingungen erfüllt sind. menschen überwachen dann nur noch die
releases und mergen nur noch releases nach main manuell."
Asked where it is set: "auto merge pro task und pro pr
einstellbar".
(Numbered after its pull request, `adr/README.md`.)

The owner, 2026-12-11: "wenn man einen task anlegt soll man optional mitgeben können self-merge" – the platform, not a
model or the orchestrating session, merges.
Asked whether to build this ADR exactly as proposed: "Ja, wie
vorgeschlagen".

## Context

Today a person merges every pull request into `develop`.
The A38 guard already decides formally when a pull request is
ready: a defect-free Review 1 comment and a Review 2 comment without blocking defects on its head, the full suite
after Review 1 ([E-59](../KONZEPT.md#e-59),
[ADR-655](655-full-suite-after-review-1.md)), the required checks green; it even leaves draft by itself
(`lifecycle.auto_ready` in `.github/pr-guard.json`).
The person's click after that adds no check the guard has not
made, and with more than a hundred open pull requests of agents it is the bottleneck.

On the same day the owner ordered a new branch flow in an instruction on the platform (the task "Branch flow develop
-> staging -> main"; "Stacking" there means the branch `staging`): "Neu deployen wir alles nach Develop und mergen alles
nach Develop.
Und neu erlauben wir auch Merges nach Develop direkt von KI-Agenten, ohne dass ein Mensch das überprüft
hat.
Danach gibt es einen Release Pull Request nach Stacking und danach gibt es einen Release Pull Request von Stacking
nach Main."
That flow is not yet recorded in this repository, and `docs/pull-request-lifecycle.md` still says that a
person merges.
This concept takes the flow as its premise: the rules that change with it are named in §8 point 4, and
the owner confirms it with decision D6 (§9).

What exists and what this concept builds on:

| Element | Where | What it already does |
|---|---|---|
| `github.merge` | [spec 03](../spec/03-api.md), [ADR-094](094-rights-profiles-and-agent-roles.md) §5–§6 | merges at exactly `head_sha`; head, criteria and duties are checked again right before the call |
| Merge criteria, separate duties | [ADR-094](094-rights-profiles-and-agent-roles.md) §5–§6 | `passed_verdicts`, `checks_green`, `github_approvals`, `separate_duties` per workgroup |
| Merge gate | [spec 16](../spec/16-ci-runners.md) §18.1 step 7 | the checks of the head `success` for gated repositories |
| Ready of the A38 guard | `docs/a38-guard.md`, `docs/pull-request-lifecycle.md` | reviews, local CI report or its waiver, required checks, human draft holds, auto-ready |
| Working modes and drivers | [ADR-098](098-working-modes.md) §1–§4 | a mode adds a driver in the runner; only a person's words switch a mode on |
| Pull requests of a task | K-41, [ADR-084](084-fix-conflicts-by-merge-commit.md) | linked pull requests with a fresh conflict state, "Fix conflicts" by merge commit |
| Release pull request | `.github/workflows/auto-release-pr.yaml`, [spec 16](../spec/16-ci-runners.md) §18.2 | opens the release pull request after each push to `develop` |
| Task booking | [ADR-387](387-tasks-the-system-books-as-completed.md) | a task is booked once its pull requests are merged or closed |

## Decision

### 1. Where auto-merge is set

- **Per task:** the working mode `auto_merge` ([ADR-098](098-working-modes.md)).
  While it is on, every pull request
  the task opened or linked is a candidate.
  It is never on by default and only a person switches it on
  (web, agent tool, or the verified words of an instruction through `task.mode`); a session may switch it off.
  Since the owner decision of 2026-12-14 the mode adds nothing: every link is a candidate without it (addendum below).
- **Per pull request:** a setting on the platform's pull request link: `on`, `off` or `inherit` (the default).
  It wins
  over the task.
  A person sets it in the task's "Pull requests" tab, in the workgroup's pull request view or with the
  agent tool (`pr auto-merge --task <t> --pr <n> on|off|inherit`); a session may only set `off` (the hosted orchestrator sets it for its user, ADR-1528).
  Amendment of 2026-12-22 (incident: DFXswiss/app#1981 was merged under a merge order through an older session's link left `inherit` while the newest session's link was `off`): an `off` holds for the pull request.
  The hub keeps one link per session's key epoch, so one pull request of one task may have several links, and links of other tasks as well.
  When any link of a core pull request is set `off`, every link of that pull request counts as `off`: of every session and task, also a link a later session creates (`agent_hub.automerge.store.PULL_OFF`).
  The strictest setting wins, the link's answer shows that effective setting, and the merge executor checks it again right before its write and refuses the hub's request with `opt_out` (ADR-1660 section 4, `agent_hub.merging.requests.PULL_OFF`).
  A person's `on` or `inherit` of one link takes back the `off` of every other link of the same pull request in the workgroup, each audited as that link's setting, so `pr auto-merge ... inherit` on the task's newest link frees the pull request again.
  An `off` of a link of another workgroup stays and keeps holding the pull request.
  Outside the core repositories an `off` of any link holds the pull request in the same way (`agent_hub.merging.requests.OUTSIDE_OFF`, #4723).
  [Pull request records](../pull-request-records.md#the-hub-acts-outside-the-core-repositories) say how its links are found and which `off` a person's `inherit` takes back there.
  The setting row keeps its link's core pull request (`repo_id`, `number`, migration `20261222193551_pr_link_auto_merge_pull`), kept current by the database at every new task link, so the check is one index probe of the pull request.
  A link that only its watch row and its task tie to the pull request keeps none there; the check finds its setting through the watch row (index `pr_link_watch_pull`, migration `20270101174000_pr_link_watch_pull`), so its `off` and its conditions hold as well, and a person's `inherit` or `on` takes that `off` back.
  A link the hub's records tie to no pull request and whose name says this one holds it too (#5367, `agent_hub.merging.requests.off_at`); a tie goes before a name, so a link tied to another pull request is that one's.
- **Workgroup switch:** a workgroup setting `auto_merge_enabled` stops every auto-merge of the workgroup at once; task
  and pull request settings stay as they are.
- The setting is a record of the platform, not a GitHub label: anyone with triage rights sets a label, also the
  author's own agent.

### 2. Never into a release branch

The driver merges only into a base the repository's trusted `.github/pr-guard.json` on the default branch lists under a
new key `auto_merge.bases` (default `["develop"]`).
`staging`, `main`, the repository's default branch when it is a
release branch, every base of a release rule ([spec 16](../spec/16-ci-runners.md) §18.2) and every branch in
`a38.exclude` are never an auto-merge base, whatever the file says.
A pull request into such a base shows
"auto-merge: release branch, a person merges it".
The release pull requests stay a person's merge.

### 3. The conditions, on exactly the current head

All of them are read fresh right before the merge call; the driver passes `head_sha`, so a head that moved in between is
`merge_outdated` and nothing merges:

1. Open, not draft, base allowed (§2), head branch in the same repository (no fork, decision D3), and no human draft
   hold, read as lifecycle reconciliation reads it (`docs/pull-request-lifecycle.md`): a hold, `draft hold
   unavailable` and `draft hold pending` all block.
   The guard's status of point 2 does not carry the hold.
2. The A38 guard's status of the head is `success`.
   That status already carries the defect-free Review 1 comment
   counted on this head, a Review 2 comment without blocking defects (one review for an opener in
   `one_review_authors`), the local CI report started after Review 1 or its waiver, and the policy and migration
   checks.
   Auto-merge no longer accepts the one review of such an opener (addendum of 2026-12-14 below, ADR-1153).
   For a repository in `a38.guard_removed` of the approval policy (today `DFXswiss/agent`), which runs no guard,
   the condition is the gate's verdict instead: the newest check run `agent/approval` on the head from the App
   `check_app_id` is `success` (ADR-871, second addendum of 2026-12-11).
3. Stricter than the guard: the newest second-run comment counted on this head reports `defects` 0.
   The guard lets a
   second run with defects that do not block the merge (`blocks_merge` false) pass; auto-merge does not, because no
   person looks at such defects before the merge.
   For an opener in `one_review_authors` without a second run this
   condition is empty.
   Since ADR-1153 it is not empty for such an opener either (addendum of 2026-12-14 below).
4. Every check of the head and of the merge commit ran and concluded `success` - stricter than Ready's reading
   (`docs/pull-request-lifecycle.md` point 3): skipped, neutral and cancelled fail except the documented skips (the
   runs of the trusted lifecycle's `ignored_workflows`, the cancellers' `nothing to run` job, the unexpanded matrix
   placeholder), and a head with nothing but those and the verdicts is `none`, which never passes (addendum of
   2026-12-15 below) -, and `agent/migrations` `success`.
   Since 2026-12-31 a skipped run of a workflow the base no longer has is a documented skip as well (addendum of 2026-12-31 below).
5. GitHub `mergeable` true and `mergeable_state` `clean`; no review `CHANGES_REQUESTED` that is still current.
6. The workgroup's merge criteria and separate duties of [ADR-094](094-rights-profiles-and-agent-roles.md) §5–§6, as
   for every `github.merge`.
7. No changed path in the protected list of §4.
8. The extra conditions of the task or the pull request, when set (decision D1): for example `github_approvals: 1`, a
   named check, or a quiet time after the last push.

A condition that is not met is shown, never forced: the task page and the pull request link show "auto-merge waiting:
<first missing condition>" in the guard's words.

### 4. What always stays with a person

The driver never merges a pull request that changes a file below `.github/` (since 2026-12-26 the whole folder: the workflows, `pr-guard.json`,
`auto-merge.json` with the classes of the addendum of 2026-12-14, `a38.json` with the jobs of the local CI report, and every other file there), `.agent/ci.json` (the platform's CI checks, read on the pull
request's base branch, [spec 16](../spec/16-ci-runners.md) §18.1 step 3), the guard (`src/agent_cli/a38_guard.py`,
`src/agent_cli/a38_review.py`, `src/agent_cli/readme_only.py`, and the approval gate that judges A38 on the platform,
`src/agent_runner/github/approval_gate.py`), the auto-merge driver and its contracts (the full built-in list is
`PROTECTED_PATHS` of `src/agent_hub/automerge/store.py`), this ADR or `docs/pull-request-lifecycle.md`.
The repository may add paths in `auto_merge.protected_paths` of the trusted file; the
built-in list cannot be shortened.
Such a pull request shows "auto-merge: protected path, a person merges it".
Otherwise
an agent could merge a change that switches its own gate off (decision D2).
Since the addendum of 2026-12-28 this no longer holds a pull request of a person whose pull requests the hub merges at once (`agent_hub.automerge.owners`).
Beside this list, the rules documents of every repository change alone and only with the release of an admin of the repository, which holds that person's pull requests as well ([ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md)).

### 5. Who merges

(Built as §10 says: the hub decides and the watching device carries the merge out; no driver of the runner decides.)
Status of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device carries the merge out any more; the hub decides and its merge executor merges (status at the end of §10).
A driver of the runner (`src/agent_runner/modes/drivers.py`) runs for a task with the mode and for a pull request set
`on`.
It wakes on the guard's status, on check events and on pushes (the CI controller already reads them); no model
polls, and the session is not woken to merge.
It requests `github.merge` with method `merge` (a merge commit, A2) under
the identity of decision D4.
With `separate_duties` that identity and its session are neither the author nor a reviewer
of the head (ADR-094 §6).
The operation is audited with `auto_merge: true` and the conditions it read.

### 6. After the merge

The task is booked as before (ADR-387).
The task's session gets a content-free notice "pull request #n merged
automatically".
The release pull request lists the auto-merged pull requests with their heads (a change of
`auto-release-pr.yaml` and of the release rule of spec 16 §18.2), so the person who releases sees what came in without
a person's click.

### 7. Refusals and conflicts

A conflict is shown as today and fixed with "Fix conflicts" ([ADR-084](084-fix-conflicts-by-merge-commit.md)); the new
head needs new reviews and a new suite, so auto-merge simply waits again.
A refused merge (`merge_outdated`,
`rights_denied`, GitHub `405` or `409`) is shown with its sentence and tried again only on the next event, never in a
loop.
After three refusals of the same head the driver stops for that pull request and tells the task owner with a
content-free notice.

### 8. Rollout

1. Contracts: the mode `auto_merge`, the pull request setting, the workgroup switch, `auto_merge.*` in
   `.github/pr-guard.json`.
2. Hub: records and routes, the switches in the web, the status line on the pull request link.
3. Runner: the driver, the conditions, the audit, the metric `agent_auto_merge_total{result}`.
4. Documents, each saying that a person merges only release branches and protected paths while auto-merge is on:
   - `docs/pull-request-lifecycle.md` ("Completion still requires human merge");
   - `docs/a38.md` (the sentences that keep "human merge" required, in the review gates, the evidence reuse and the
     enforce and observe modes), `docs/a38-guard.md` (step 8 "A human merges", auto-ready that "never bypasses …
     human merge", and the enforce and observe modes) and `docs/local-ci-v1.md` ("… review gates, and human merge");
   - `CONTRIBUTING.md` (the rule "A human merges" and its review steps); `AGENTS.md` held a merge sentence too, which the owner removed on 2026-12-11;
   - `docs/central-operation.md` §15 ("Merging by a program.
     A human merges.", the explanation of DESIGN.md §25.18)
     and a row of the table in `docs/platform/PLATFORM-DESIGN.md` §5 for the DESIGN.md sections this ADR replaces
     (see "Deviation from DESIGN.md"; DESIGN.md itself stays unchanged);
   - the row `a38` of ADR-098 and decision 7 of `docs/platform/decisions/KOR-72.md` ("merge stays human" unless
     auto-merge is on), the session rules and the guide.

   ADR-640 lets the owner merge the pull requests of the tasks the business agent proposes.
   The hub cannot tell those pull requests from others: they are ordinary tasks the owner captures, in the same repositories, with no mark of their origin.
   So the owner decision of 2026-12-14 (merge by default, below) supersedes ADR-640's "the owner merges" for pull requests into `develop`; releases stay the owner's merge, and ADR-640 notes the change.

   The legacy client stays as it is: its skills (`src/agent_cli/skills/`) and the issue coordinator
   (`docs/issue-coordinator.md`) never merge and wait for a merge by a person.
   Auto-merge is set only on the platform's
   records of a task or a pull request link (§1), so it never applies to their pull requests.
5. The release pull request body (§6).
6. First `DFXswiss/agent` with `develop`, then every other repository by its own `.github/pr-guard.json`.

## 9. Decisions of the owner

The owner answered on 2026-12-11 "Ja, wie vorgeschlagen": every decision is taken as proposed.

- #: D1
  - Question: May a task or a pull request define extra conditions (a person's approval, named checks, a quiet time)?
  - Proposal: yes, optional; the conditions of §3 are the default
  - Owner's answer (2026-12-11): yes, as proposed
- #: D2
  - Question: Do the protected paths of §4 always stay with a person?
  - Proposal: yes
  - Owner's answer (2026-12-11): yes; superseded on 2026-12-28 for the pull requests of a person whose pull requests the hub merges at once (addendum of that day)
- #: D3
  - Question: May a pull request from a fork be merged automatically?
  - Proposal: no
  - Owner's answer (2026-12-11): no
- #: D4
  - Question: Who merges: a separate merge account of the organization, or the task owner's identity?
  - Proposal: a separate merge account, so that author, reviewer and merger stay apart
  - Owner's answer (2026-12-11): a separate merge account of the organization
- #: D5
  - Question: Build only after the owner accepted this ADR?
  - Proposal: yes
  - Owner's answer (2026-12-11): yes: accepted, build now
- #: D6
  - Question: Is the branch flow of the Context (pull requests to `develop`, releases `develop` → `staging` → `main` merged by people) the premise of auto-merge?
  - Proposal: yes
  - Owner's answer (2026-12-11): yes

## 10. How it is built

[ADR-820](820-a-device-decides-nothing.md) (rule E-76, accepted one day after this concept was written) forbids a new
decision on a device. §5 placed the driver in the runner; it is built instead as a decision of the **hub** that the
watching device carries out, on the central watch of linked pull requests
([ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md), `GET`/`POST /v1/device/pr-watch`), so no
device chooses, admits or schedules anything for auto-merge, and no working-mode driver of the runner is added.

1. **Settings (hub records).**
   The mode `auto_merge` is an entry of the catalogue (`contracts/modes/auto_merge.json`;
   `task create --mode auto_merge`, short `--auto-merge`, and the mode choice of the web's task form).
   The setting of a
   pull request is `hub.pr_link_auto_merge` per link (`on`, `off`, `inherit`; the extra conditions of D1:
   `github_approvals` 0-10, `checks` up to 20 check or status names, `quiet_minutes` 0-1440), set by a person with
   `wg:write` (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`; the agent tool's `pr auto-merge`; the web's
   pull request view); since 2026-12-29 also by an admin of the organization while the workgroup is not archived
   ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md), amendment of that day).
   The workgroup switch is `hub.auto_merge_release` (`enabled`, false without a row) together with
   the merge account of D4 (`identity_id`: the record of a company account of the organization, ADR-681), set by an
   admin of the organization (`GET`/`PUT /v1/workgroups/{wg}/auto-merge`).
   The records are never deleted (E-66); every
   change is audited (`pr.auto_merge_setting`, `workgroup.auto_merge`).
2. **Candidates (hub).**
   A link is a candidate when its setting is `on`, or `inherit` while the mode is on for its task;
   the switch of the workgroup is on and names a merge account; its task is open; and the hub has not stopped it (§7).
   Only then does the assignment item of the watch carry `auto_merge`: the built-in protected paths of §4, the names of
   the release branches (`staging`, `main`), the extra checks to read and an `attempt` the hub orders (below).
   A link
   that is no candidate gets no field, and the device reads nothing more than today - except a link whose **outcome
   is pending** (state `merging`: the hub ordered an attempt and has not taken its outcome): it stays assigned with
   its field, also once its pull request has an outcome, its task is closed, a person's setting restarted it, nothing
   wants it any more, the switch is off or the merge account is no longer valid, until the hub took the device's report
   of that attempt, so the hub's own merge is not lost while the device that carried it out still watches the link.
   Only the field of a candidate that no person's setting restarted since the order carries the `attempt` as an order
   (and names the merge account only while the workgroup holds nothing); for any other link it is null and the field
   names only the attempt's ID to report (`pending_attempt`), so a device that has not begun the attempt never carries
   it out after auto-merge was stopped or restarted: it reports the outcome it stored, or records an attempt it never
   began as `outdated`, which ends the pending state (a later candidate gets a new attempt).
   A person's setting on a
   link whose outcome is pending keeps the attempt for that report only: `merged` is taken, a refusal or an outdated
   attempt starts the link afresh as the setting asks.
   A link the device cannot open (no record of its session, no key
   of its epoch) is reported `checking` and carries nothing out: the attempt its field names - ordered or pending - is
   reported like a pending one (the stored outcome, or `outdated` for an attempt without a row), so it leaves `merging`
   too.
   One case waits: a row the device holds without an outcome (its daemon stopped during the merge call) is settled
   from the pull request with the merge account, so while the field names none, or while the device cannot open the
   link, it is not reported - the link stays `merging` until the account is valid again and the link opens, and
   nothing merges meanwhile.
   The device keeps a task's attempt rows until each is reported (its wipe of a closed task
   waits for them): the answer of the report that carried the outcome took it, or the hub answered that it no longer
   awaits the attempt (`POST /v1/device/auto-merge-attempts`: the device names its unreported rows after each round,
   and the hub names those no link is `merging` with any more - it took their outcomes although the answer was lost, or
   the link waits for them no more), so a row of a link the hub no longer assigns to the device ends by the hub's
   answer, never by a time of the device's own.
   Only a task the device still may read waits so: of a task it recorded
   `gone` (unassigned from the task's workgroup, ADR-776 section 1) the hub never ends an attempt - it assigns links
   only in workgroups the device serves and answers no report from outside them -, so the wipe does not wait for its
   rows and they go with it (`taskwipe.wipe.GATES`, gate `auto_merge`).
   Such a closed task is never reopened or
   woken, and its report stores
   nothing but that outcome and the link's place in the assignment order (no merge state, notice, session or audit of
   the conflict watch).
3. **Facts (device, measured).**
   For an item with `auto_merge` the watching device reads the pull request's facts on
   its current head and reports them with the item (`auto_merge.facts`): open, draft, fork; the human draft hold as
   lifecycle reconciliation reads it; whether the base is listed in `auto_merge.bases` of the trusted
   `.github/pr-guard.json` on the default branch (default `["develop"]`), whether it is a release branch the hub named,
   the default branch, a base of `a38.exclude`, or a base of a release rule; the state of the A38 guard's status on the
   head (for a repository in `a38.guard_removed`, the state of the gate's `agent/approval` from the App `check_app_id`
   instead, point 2 of section 3); the newest counted second-run comment of the head (`clean` only when its block
   names exactly the head and reports the integer defects 0, `defects`, else `missing`, also for an opener in
   `one_review_authors` without a second run); the state of the head's and the merge commit's checks, `success` only
   when every one ran and concluded `success` (addendum of 2026-12-15 below), and of `agent/migrations`; `mergeable` with `mergeable_state` `clean`; a still
   current `CHANGES_REQUESTED`; whether the workgroup's merge criteria and separate duties of ADR-094 hold for the merge
   account; whether a changed path matches the hub's protected paths or the repository's `auto_merge.protected_paths`;
   the GitHub approvals of the head, the state of the named checks and the time of the head's commit.
   Since ADR-1153 the fact `review2` is `clean` only with the model the approval policy names, and `missing` instead of `waived` for an opener in `one_review_authors` without a second run (addendum of 2026-12-14 below).
   Every fact is a
   flag, a count, a state word or a time - no name, path or text of the repository reaches the hub - and the head and
   the facts reach it only as opaque keys (`head_key`, `facts_key`, like the conflict key of ADR-608).
   A fact that
   cannot be read is reported as its failing value, never as a pass.
4. **Decision (hub).**
   The hub checks the conditions of §3 on the facts in their order (`agent_hub.automerge.
   conditions`) and keeps the first one that is missing as the link's state (`hub.auto_merge_state`): `waiting` with
   its reason, or - when none is missing and the hub has not yet ordered a merge of the same `facts_key` - `merging`
   with a new `attempt`, which the answer of the report hands to the device at once.
5. **Merge (device, carried out).**
   The device carries out an `attempt` only when it reads, right before the merge
   call, the same head and the same `facts_key` the hub decided on; otherwise it reports the attempt `outdated` and the
   hub decides again on the new facts.
   The merge is the merge call of `github.merge` (`PUT …/pulls/{n}/merge` with
   `sha` = the head, method `merge`, GitHub's `405` and `409` passed on as there) with the merge account of the
   workgroup.
   No session merges and no model is asked, so the merger is never the author or a reviewer of the head
   (ADR-094 §6).
6. **Outcome (hub).**
   The next report carries the attempt's outcome (`merged`, `refused` with the code, `outdated`).
   `merged` ends the link's auto-merge (`merged`); a refusal counts against the head (`refusals`) and the hub orders
   again only on new facts, never in a loop; after three refusals of the same head the state is `stopped` and the task
   owner sees it on the task.
   Amended by #4697: that end is the head's, so a new head is decided anew (`store.Link.moved`); an `off` a person set stays.
   Attempts GitHub gave no clear answer to (a server error, a timeout, a rate limit) say nothing about the head and count nothing: the hub orders the same facts again, and its executor waits between its writes ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4).
   Each order and outcome is audited `pr.auto_merge` with the facts the hub decided on, and
   counted in `agent_auto_merge_total{result}`.
   So is every new head or new first missing condition of a waiting
   candidate, and a candidate without facts with the reason the hub names for it and its detail whenever either changes (event `waiting`, the
   condition or the reason without facts as `reason`, attempt null; addendum of 2026-12-15 below): the task records why its candidate waits, and its sessions read it
   from the task's audit (#1028 waited an hour on `guard` `missing`, while no approval gate judged its repository,
   without such a record).
   A link the workgroup holds (`workgroup_off`, `no_merge_account`) is no candidate: its
   reason is only shown (§7), not recorded on the task.
7. **Shown.**
   `GET /v1/workgroups/{wg}/pr-links`, the single link and `pr show` carry `auto_merge` (setting,
   whether it is in effect, state, reason, refusals, time); the web shows "Auto-merge: waiting - <reason>" on the
   task's pull request and the workgroup's switch on its settings page.
   The reasons are fixed words (`release_base`,
   `protected_path`, `fork`, `draft`, `guard`, `review2`, `checks`, …) that the clients translate.

8. **Built and not built.**
   The notice to the task's session after a merge and after a refusal or a stop is built since the owner decision of 2026-12-14 (below, `tell`).
   Not built yet (open, each its own pull request) is the notice to the task owner, as a person, after three refusals (§6, §7): until then the task's pull request shows `stopped`.
   Not built yet either is the list of auto-merged pull requests in the body of the release pull request (§6, §8 point 5), a change of `.github/workflows/auto-release-pr.yaml`, a protected path that a person reviews and merges; until then the release pull request lists its commits as today.
   The
   sentence "A human merges; claim completion only after that merge is verified." of `AGENTS.md` was removed by the
   owner's decision of 2026-12-11; `CONTRIBUTING.md` carries the merge rule.
9. **The hub decides a finished link itself (amendment of 2026-12-22, pull request #2083).**
   The owner's words of 2026-12-22: „ich will das agent die offenen pr selber merged“.
   Until then the decision ran only inside a device's report (point 4), once per tick of the keeper of the task's newest main session (two minutes), and never without such a device.
   The hub now also decides a link whose pull request its own records show finished: no draft, Review 1 and Review 2 of exactly the head without a defect, no failed check, kept facts of that head without a failure and newer than the reader's newest change.
   It decides right after a facts build that finds it finished, and in a sweep every few seconds (`agent_hub.automerge.hubdecide`, job `automerge.hub_decide`), only while the hub hands attempts to its merge executor (`merging.policy.hands_over`).
   It is the report's decision (`store.decide`) with the report's locks in the report's order, so every condition, setting, opt-out (section 1, an `off` of any link of the pull request), class, merge order, workgroup switch and freeze holds alike, and the workgroup's default rules and a person's merge orders stay two separate levels.
   The audit lock serializes it with every report, and `decide` orders nothing for a link in `merging`, so one head never gets two orders.
   The hub keeps the decision only when it handed an attempt to the executor and nothing is left for a device to carry out or say (no Ready, no start of the light checks, no notice); any other decision is rolled back and left to the next report.
   The Ready of a draft stays with the report until WP-29b ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), #1939) moves it to the hub.
   A report tries at most `store.HAND_OVERS_PER_REPORT` hand-overs; the hub's own pass has its own bound (`hubdecide.HAND_OVERS_PER_PASS`, with `SCAN_LIMIT` pull requests and links read, of each pull request its `ROWS_PER_PULL` newest task links, and `DECIDE_PER_PASS` decided per pass), and its audit rows name the actor `hub`.
   The links of those pull requests are read by key, one probe per row in a fixed order: the task links of a pull request, their involvement, then the link and its state, so the read stays below 100 ms also on tables without statistics (#4109).
   Amended on 2026-12-28 by the owner's rule that the hub always merges at once: the hub decides a waiting link again as soon as its last condition turns true, without a device and without new facts.
   It takes the end of an attempt its executor carried out (`_ENDED_ATTEMPT`: a link `merging` whose request ended) and keeps that decision when it carries nothing else for a device than the notice of the outcome (`_outcome_only`).
   It takes only the outcome of an attempt that the state locked for the decision shows as handed over before (`_handed_before`), so an `outdated` answer of the hub's queue to a first order is no outcome (Review 2 of #3843).
   A decision whose order never reached the executor is rolled back, whatever else it took (`_unhanded_order`), so the pass never counts a refusal of its own queue against the link and never stops a link for one; its limit of hand-overs (`HAND_OVERS_PER_PASS`) still counts every try, refused ones included (`store.decide`).
   The notice of such an outcome (`merged`, `refused`, `stopped`) is kept with the link's state (`untold`, migration `20261228174507_auto_merge_untold`), and the link stays assigned until the device's next report hands it to the session, exactly once.
   A report with the reason `unopened` neither hands the kept notice over nor consumes it, because a device that cannot open the link hands no tell to the session (`Report.unopened`, Review 2 of #3843).
   A report whose answer is lost after the hub committed it still consumes the notice, because this protocol has no receipt yet.
   A report with an outcome, a Ready or a failed Ready of its own tells that first and hands the kept notice over at the report after it; a newer outcome of the hub replaces a kept notice of the same or a lower rank, and so does a newer outcome a report takes itself, so an old refusal is never told after a later merge.
   A closed task is told nothing: its kept notice keeps no link assigned.
   So a head refused because it was pushed over (`stale_head`) no longer holds the new finished head until a device reports.
   Where the hub itself moved the head with its merge of the base, that end is no refusal: the attempt is `outdated`, and the task is told nothing ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "No model turn").
   A refusal of the same facts still orders nothing again, and `MAX_REFUSALS` of one head stop the link, which stays stopped for that head until a person sets it again; a new head is decided anew (point 6).
   Since #4209 finding and order are two things.
   Finding: each statement of the sweep reads windows instead of all finished pull requests, the next `FINISHED_WINDOW_LIMIT` keys of its partial index after its cursor (`_FINISHED_AFTER`), whether they qualify or not, at most `WINDOWS_PER_SWEEP` per sweep, each call within 100 ms (ADR-1191).
   The cursor always moves past the window, whatever a pass decides; a short window ends the round and the next one begins at the start.
   Order: one waiting list in memory (`hubdecide.WAITING`) holds an entry per finished pull request of the hub with the time it is due, and a pass reads the first `SCAN_LIMIT` due ones by name and decides their links in that order, `DECIDE_PER_PASS` at most.
   A pull request never decided (found by a window, after a restart as well), woken by a write, whose live attempt ended, or not gone through in full by its pass is due now.
   A pull request whose links a pass decided without an order waits on the same build for `TRIED_SECONDS`, the safety net for what no write announces, and is then due again.
   Each pass takes first the newest build, due now before due again, and then the longest due: those due now in the order they became due, then those due again (`_taken`, Review 2 of #4209 at ac436270).
   So a pull request that turns ready with the newest build comes in the first sweeps whatever else is due, and nothing starves.
   One a write wakes stands behind those due now and ahead of every one due again, whatever its build: a pass promotes to due now only a pull request it split, never one it took and did not reach (Review 1 of #4320 at 3eb9e02f), unless it read a newer build of it.
   A build's own pass is the exception, as its build may carry a Ready under the same build time (state rule 4 of `Waiting`, Review 2 of #4320).
   A write that may let a waiting link pass makes the pull requests it concerns due now, in the order they were due, and wakes the job (`hubdecide.again`): the end of a freeze, a person's setting (also the end of a wait for a person), the workgroup switch, a merge order made or ended, a merge rule saved, and an earlier pull request of the repository closed.
   A pass that such a write overtook lets none of its pull requests wait.
   A pull request with a live attempt is not due; up to `LIVE_LIMIT` of them are asked per pass, in turn, whether the attempt ended, and one whose attempt ended is due now, in the order they were asked.
   A pass reads its windows, the live attempts it asks, the pull requests by name, their links and their live attempts in one snapshot, so an attempt that ends meanwhile is seen live or ended by every read of the pass alike.
   A newer build of a waiting pull request makes it due now, and a build that finds a pull request finished decides it at once, as before.
   The list holds at most `WAITING_MAX` entries (20,000); beyond it the entries that would be taken last are dropped - those with a live attempt, then those that wait, then those due again, and due ones only of the latest turns while nothing else is left -, and since they are still finished the windows find them again within a round.
   One left out while every entry is due is not decided until it gets a place, which takes more finished pull requests of the hub than the list holds.
   A round of the windows is floor(N / 100) + 1 windows for N finished pull requests (`FINISHED_WINDOW_LIMIT`), as it ends at its first short window, which is empty when N is a multiple of 100.
   So a pull request is found again within ceil((floor(N / 100) + 1) / 5) sweeps (`WINDOWS_PER_SWEEP`): 2 at 500, where key 500 of the second round comes in sweep three, and 26 at 12,500.
   A pass ends after `DECIDE_PER_PASS` decided links, after `HAND_OVERS_PER_PASS` tried hand-overs, refused ones included, or at another transaction's lock.
   A lock at the first place of a sweep, the newest build, sets that pull request aside instead, and the pass goes on with the longest due.
   The first place tries at most one hand-over less than `HAND_OVERS_PER_PASS` while the pass took anything else, so the longest due always has a try (Review 2 of #4320).
   The pull request it splits stays due now with its turn and the links the pass decided of it, also one that was due again, and the next sweep skips them while the build and the generation are the same (`Waiting.decided`), so no link is decided twice on the same state; a newer build clears them.
   A build's own pass skips nothing and starts them anew, because a build may carry new facts under the same build time (`hubfacts._carry` after the hub's Ready), so it still decides every link of its pull request at once.
   It voids them already when it takes its mark and writes that mark into the entry (state rule 7, the carry revision), so no pass with a lower mark writes them back and no pass with a higher mark skips them, in either order of settling.
   A pull request without an entry keeps its marks - of a carry, of the pass that removed its entry, of an entry dropped at the bound - and whoever enters it next starts it with them (state rule 8): a pass below them enters it due now without skipped links, one not below them settles it with its own mark.
   Marks are kept for at most `WAITING_MAX` pull requests and past that under one floor for all, below which a pass decides again and never skips.
   The state rules of an entry say who may write what, by which mark (`hubdecide.Waiting`, Review 2 of #4320).
   A mark is a turn a pass takes before its snapshot begins, after every commit it must see (`_mark`); an entry a pass handed an attempt of gets the turn `_settle` takes after the hand-over's commit (state rule 3).
   An entry keeps the highest mark of a pass that settled it (`Waiting.settled`) and the highest mark of a read that found it finished (`Waiting.seen`), the windows included.
   A pass settles an entry or caches skipped links only while the first is not above its own mark and the entry's build is not newer than the one it read, and it removes an entry it reads no longer finished only while the second is not above its own mark; otherwise it leaves the entry as it is.
   What a pass wrote to the database itself it writes whatever the entry holds: one it handed an attempt of is asked in turn on the newer build, and one of which it took an attempt's outcome is, only where the rule before leaves the entry to a newer read, due now on the newer build when it was not due, without skipped links.
   A pass that took a pull request and reached none of its links leaves it as it was, unless it read a newer build of it or it is a build's own pass, whose build may carry facts under the same build time: it takes that build as the windows take a newer one and writes its mark.
   `test_two_overlapping_passes_keep_every_invariant` goes through every order of two overlapping passes for one pull request, with locks at each place, refused hand-overs, a carried Ready and a removed pull request, and then the next sweep.
   Where the lower mark read the newer build, the build's own pass of that build comes as a third pass with a higher mark, in each place of the settlings.
   In each a live attempt is never forgotten and its end never skipped, a newer snapshot's result and a newer build are never lost to an older pass, and a split, newly built or carried pull request is due now.
   The simulations prove these bounds, and no others are claimed.
   In the scenes of `test_hubdecide_order.py` the ready one with the newest build is decided in the sweep of the event or the next: a freeze ended, a restart, a wake of a workgroup, and a new build whose own pass a lock ended, each at 280 finished pull requests of two links and at 12,500 of one, and 100 refused hand-overs ahead of it.
   So is the one with the oldest build that a write of its workgroup wakes alone among 280 that wait or are due again in turn.
   In the scene of `test_hubdecide_progress.py` every pull request that turns is decided within its 46 sweeps.
   Before #4209 every sweep read all finished pull requests, the newest build first, with statements over 100 ms at 12,500; a ready one the windows have not found yet now comes one sweep later.

Without a merge account, with the workgroup switch off, or with any fact unread, nothing merges (fail closed); what the
owner must do to set it up - since 2026-12-14 the merge account, as the switch is on by default - is in
`docs/platform/runbooks/auto-merge.md`.

## Addendum of 2026-12-15: the hub names why it has no facts (ADR-1316 P5)

On 2026-12-15 from about 18:30 to 19:10 UTC ten finished pull requests waited with the reason `unread`, and nothing said why.
The watching device read the facts with the shared company installation, whose budget was spent; `facts_of` turned the error into no facts and only logged it, and the hub turned missing facts into `unread`.
Since this addendum the hub never decides `unread` any more.
A report of a candidate without facts carries why the device's read failed (`read_error`: its client's code, the HTTP status, the points remaining and GitHub's reset - the device's own state, no decision), and waits with the reason the hub names from it and from its own records of the link's pull request (`agent_hub.automerge.reads`), the first that applies:
- `read_throttled` with `source` `device`: GitHub held the device's read by a rate limit (`rate_limited`, `429`, or `403` with no points left) - the incident's case; `read_failed` with `source` `device` for any other failure the device reported.
  The device's cause comes first, also for a link the hub cannot tie or of an unlisted repository: it is the cause of the missing facts.
- `not_tied`: no involvement row of the link carries a task link of a core pull request, so the hub cannot tie the sealed link to a pull request it reads (ADR-1137) and cannot tell why.
  It may be a repository outside the core list, a person's row, rows written before the core pull requests, or a device that does not send the pull request.
  D-2 of ADR-1316 was decided by the orchestrator on 2026-12-15 under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone), reversible by the owner: the hub's coordination covers every repository the hub's Apps are installed on; until that is built, `not_tied` and `not_core` hold for a link outside the core list, and there is no fallback.
- `not_core`: the link's pull request is in a repository that is no longer on the core list.
- Without a cause from the device, the hub's reader only where it is what is missing, the hub's own row of the pull request: `read_failed` with `source` `hub` (no App, GitHub does not let the App read the repository, or the reader's newest read failed), `read_throttled` with `source` `hub` (the reader's guard holds every read), or `not_read_yet` (the period of its reconciliation).
- `read_failed` with `source` `device` and no cause: the hub reads the pull request, but the device read no facts and named no cause (a runner before this addendum).

The reader records every read GitHub refused or that did not reach it on the repository (`hub.core_repo.read_failure*`) until a reconciliation succeeds.
The reason and its detail are kept with the link's state (`hub.auto_merge_state.reason_detail`), audited `pr.auto_merge` (event `waiting`, the detail as `read_*` without GitHub's message) whenever either changes, and shown with the link (`detail`, absent with every other reason but `constraints_unjudged`; `pr show`, the task's pull request page).
With `constraints_unjudged` the detail names why the hub keeps no current constraints of the workgroup and what repairs it ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md), amendment of D-7 of 2026-12-31).
No device writes a notice of it (no coordination on the device, E-88): the hub-written notice of ADR-1316 P4 tells the session.
`unread` stays only on a row a previous hub wrote.
The facts themselves are still read by the watching device in this step; that the hub builds them from its own reader and the device stops reading them is the next step of work package P5 of ADR-1316.

## Addendum of 2026-12-15: the hub builds the facts; the device only carries out orders (ADR-1316 P5)

The hub builds the facts of a candidate in a core repository itself (`agent_hub.automerge.hubfacts`), with its reader's read-only App (ADR-1137), and keeps them per pull request and head (`hub.core_pull_facts`).
The reader's writes drive the build: a pull request without a build, a moved head, a change the reader recorded after the build's read, or a build older than five minutes is built again within the reader's next passes, at most five per pass, never on every tick.
Amendment of 2026-12-22 (#2043): the builds go in the order of `hubfacts._RANK`, and each pass builds up to two of the first ranks before its reconciliation and queued reads, then up to five after them.
The order: a live merge request; a pull request that may be finished by the reader's own rows (both reviews without defect at its head, no failed check) or was taken out of draft, whose facts are not current; such a one whose facts merely aged; a moved head; any other change; aged facts; and last the aged facts of a pull request that cannot be merged and a build that failed after the last change.
Before, the least recently built came first, about two builds a minute for 360 open pull requests: a finished pull request waited an hour and more for facts of its current state.
Amendment of 2026-12-24 (#2576): every change comes before every rebuild of facts that merely aged, also those of a finished pull request, which had filled every pass while dozens of finished pull requests were open.
The order is now: a live merge request; a finished or readied pull request whose facts are not current; any other change, also a pull request without a build; a finished one whose facts merely aged; aged facts; and last the aged facts of a pull request that cannot be merged and a build that failed after the last change.
Amendment of 2026-12-24 (#2599): within the other changes a head without facts - no build yet, or a moved head - comes first, because a push to the base changes every open pull request at once and a new head must not wait behind those.
Each pass builds the changes first, then up to 24 of all after its reads, four at once, and each build takes the next due pull request when it starts.
A pull request that cannot be merged as it is is built again after eight minutes instead of five.
A build that failed after the last change is not built again for a minute (`hubfacts.FAILED_RETRY_S`), so the second call of a pass does not read it again.
The reader measures what waits and logs an error for a head whose change waits longer than two minutes (`hubfacts.LATE_S`).
Amendment of 2026-12-28: the open release pull request `staging` -> `main` of DFXswiss/agent is due without a link and has the rank of a live merge request ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 15).
Amendment of 2026-12-26 (#2864 and its follow-up): the facts of a pull request with two clean reviews of its head are renewed once they are older than seven minutes (`hubfacts.RENEW_S`), in turns with the changes of others: every second build puts such a renewal before them.
Where Review 2 follows the merge by the setting of the repository and base or by an admin's release (`agent_hub.automerge.mergerules`), a clean Review 1 alone is enough for the renewal.
A pull request that cannot be merged as it is and did not change, for example with a failed check or a conflict, is renewed after eight minutes instead (`hubfacts.REBUILD_UNMERGEABLE_S`).
A merge request, a finished or readied pull request that changed and a head without facts come before both and use up neither's turn, so neither the renewals nor the changes starve.
Before, those rebuilds waited until no change was left, which on a busy day never came: the facts passed their limit of ten minutes, and the hub neither merged the finished pull requests nor took them out of draft.
While the guard is slow, only changes are built, as before.
Amended on 2026-12-24 (the follow-up of #2576): a build that failed with nothing changed since keeps the last rank for as long as nothing changes, and is counted as failing (`agent_hub_pull_facts_failing`), never as a late change.
A pull request without any build waits from the later of its change and the time the hub process first found it due, so one that only now became due is not measured late for an old change.
The measure runs also while the guard holds the reader, and the alert rule `agent-hub-pull-facts-late` fires as soon as the oldest wait passes two minutes.
One call of the builds starts new ones for at most 30 seconds (`hubfacts.PASS_S`), one at a time with the client of the one App of DFX Agent, whose requests are synchronous.
A rebuild of a head that did not move reads no commit or comparison of two SHAs again: they stay without their patches across passes (`hubfacts.SETTLED`).
The files of a pull request are read from GitHub by every build and never kept across passes, because no path names the head GitHub lists them at.
Such a change is one of the pull request, of a check run or status of its head or of an A38 review comment, by any writer (`hub.core_pull.changed_at`); a reconciliation that changes nothing is none.
The decision takes the kept facts only while they are fresh: built for exactly the current head without a failure since, at most ten minutes ago, after the reader's newest change of the pull request, and while the reader reads the repository (not throttled, no read error, no failed read but GitHub's rate limit).
A review that requests changes, a red check or a red guard written after the build therefore gives no order until the next build, and an old build under a held reader none either: the link waits with the reader's state or `not_read_yet`.
Amended on 2026-12-26 ([ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md)): that build begins at once by the event, and until it ends the reason names the condition the hub's own row shows as missing instead of `not_read_yet`.
The check runs and statuses are kept once (E-67): a link's named checks are computed from `hub.core_check`, the reader's rows of the head and the rows of GitHub's merge commit the build writes there by its SHA.
Its REST reads send GitHub's ETag again (`If-None-Match`), so an unchanged answer costs no budget.
The device's rules the build needs are copied into `agent_hub.automerge.rules` (the hub image installs only the hub and the core), each with a test that feeds the same GitHub answers to the copy and to the device's original.
A fact the App cannot read is its failing value, as on the device; a build that fails as a whole is kept with its code, and the hub names it to the task (`read_failed`, `source` `hub`, rule 8 of `reads.reason_of`); a head not built yet is `not_read_yet`.
The reason without facts is therefore the hub's own: its reader's state is named also while it has a row of the pull request, because the reader builds the facts, and `read_failed` with `source` `device` is never decided any more.
The hub no longer asks for `read_errors`; a `read_error` an older runner sends all the same is taken in its form and ignored like its facts, because a device's read is no cause of facts the hub builds.
A link of a repository outside the core list stays `not_tied` or `not_core` until the hub's coordination covers it (decision D-2 of ADR-1316, taken by the orchestrator on 2026-12-15 under the owner's mandate of that day and reversible by the owner).

Decision A (2026-12-15, D-7 of ADR-1316), decided by the orchestrator (the coordinating session of the task) under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone) and reversible by the owner: the hub builds every fact except `criteria`.
The workgroup's merge criteria, separate duties and protected branches are sealed for the hub, and review verdicts and committers live in the device's store, so `criteria` is enforced only where it always was enforced as well: by `github.merge`'s own checks under the merge lock right before the call (`merge_checks`).
`merge._decide` does not check decision D4: the merger is none of the people of the head - its author, the posters of the Review 1 and Review 2 comments the guard counts for the head (the merger is no reviewer), an approver of the head (its own approval never counted), the authors and committers of its commits.
So the attempt reads exactly that under the lock - the counted review comments of the ordered head (`review_rule.facts`, the guard's selection), the pull request's reviews and commits and the merge account's own user (`duties_hold`).
It refuses a breach, or a read GitHub refuses (a 403 that is no rate limit, a 404, an answer out of form), as `refused` with `rights_denied`, which the hub tells the session and counts against the head.
A transient failure of GitHub under the lock (its rate limit, a 5xx, a network error) is no refusal: the attempt ends `outdated` without a code, is not counted against the head, and the hub orders it again on its next decision, so a quota stall never stops auto-merge of a head.
Agent CI's merge gate is no fact the hub builds: the hub cannot know which repositories the CI controller gates.
A head whose checks the gate waits for under the lock (`merge._decide`: its checks of agent CI missing, pending or red) ends the attempt `outdated` without a code, not counted against the head: the head waits for its CI and is ordered again.
A gate that holds for good - no app named by the CI controller, no valid `.agent/ci.json` on the base - is `refused` with `rights_denied` and counted, so it stops after three refusals of the head instead of being ordered again without a bound.
The other facts only the hub builds (changes requested, approvals, the named and required checks, the guard, the draft hold, the quiet time) are not read again under the lock; their freshness is the hub's (above), and `github.merge`'s own checks still hold the text rule, the A38 review rule and the light checks of the head.
There is no feature switch and no fallback to the device's facts.

The device reads no facts any more: a report item carries the outcome of an attempt and `facts` null, which a hub before this addendum requires and this hub ignores (also the facts an older runner still reports).
An ordered attempt without the head in the clear - a link the previous hub left `merging` - is never carried out: the device records it `outdated` and reports it, so the new hub releases the link without counting it.
The release raises the runner version ([KONZEPT E-89](../KONZEPT.md#e-89): `RUNNER_VERSION` and `MINIMUM` 2), so the runners are updated before the hub.
Every order names the head in the clear beside its key (`head_sha` of `attempt`, `dispatch`, `ready` and `tell`), and the device compares that head instead of a key of its own: under the merge lock the attempt reads the pull request again and merges only when it is open, at exactly the ordered head, on the locked base and mergeable without a conflict (`still`).
The device's attempt row keeps the head (`runner.auto_merge_attempt.head_sha`), so a merge call whose answer was lost is settled `merged` only by a merge of exactly that head.
The answer that orders the attempt of a classed link names the class (`change_class`), which the device's merge comment names; a tell of a red guard names its source (`guard_source`).
The device carries out orders this way until the hub holds a write credential of its own (decision D-1 of ADR-1316, decided by the owner on 2026-12-18 for the merge; ADR-1660 builds the hub's merge executor, and the device's path ends where it runs).

Status of 2026-12-21 (WP-29a, item RG-04 of the runner logic inventory, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): the device's path has ended.
The hub orders no device to merge; an attempt goes only to its merge executor (ADR-1660).
A candidate whose attempt the hub cannot hand over waits with the reason why - `executor_unavailable`, `out_of_scope` or `constraints_unjudged` - and is decided again at its next report.
The runner's `carry_out`, its checks under the merge lock and its merge call are removed; an attempt an older hub still orders is recorded `outdated` with no GitHub write.
An attempt a device was ordered before the deploy is still reported and settled (`pending_attempt`, `POST /v1/device/auto-merge-attempts`).
The minimum runner version does not change (contracts/changes/ADR-695.md, "Only the hub's merge executor merges").

## Addendum of 2026-12-14: Markdown-only and tests-only pull requests

The owner decided on 2026-12-14 that two low-risk classes no longer need a person: a pull request whose every changed file
is a `.md` file, and one whose every changed file is a test file (unit, integration or e2e test, test fixture,
snapshot), are merged by this mechanism as soon as the conditions of §3 hold.
Everything else stays as it is, a pull request that mixes a class with anything else is in no class, and a file in
doubt is in no class (fail closed).
The conditions are exactly those of §3: the classes add no gate and remove none.

1. **Where it is set.**
   Per repository, in the trusted `.github/auto-merge.json` on the default branch (schema `auto-merge/v1`,
   `contracts/changes/ADR-695.md`, "Classes"): `classes.markdown` and `classes.tests`, each with the glob patterns of
   the repository's own conventions (`paths`) and optional exceptions (`except`).
   It is a file of its own and not a key of `.github/pr-guard.json`, because every repository pins the guard to a
   reviewed commit whose schema refuses an unknown key of that file: a new key would turn its guard red until the pin
   moves.
   `.github/auto-merge.json` is a built-in protected path of §4, so a change of the classes stays with a person.
2. **Candidates.**
   A link whose setting is `inherit` while its task's mode is off - the default - is a candidate under the workgroup
   switch and the merge account of §10 point 1, but only through the classes: its assignment carries `by_class`.
   The setting `off` keeps a link out; `on` or the mode make the classes irrelevant.
3. **The class (device, measured).**
   For such a link the device reads the trusted file and the pull request's full list of changed paths at the current
   head (both paths of a rename, the path of a deletion) and reports `change_class`: `markdown` when the markdown class
   takes every path and every path is a `.md` file, else `tests` when the tests class takes every path, else `none` -
   also for an empty list, a list GitHub may have cut, and a missing or malformed file.
   A head in no class needs no other read: its other facts are reported at their failing values.
   The patterns live in the repository's file, not in the platform's code.
4. **Decision (hub).**
   For a head in a class the hub decides exactly as §10 point 4 decides; a head in no class waits with no reason and no
   audit row, and the link shows no auto-merge state, because nothing wanted it.
   A new head is classed anew: a head that changes after the reviews needs its own reviews (§3) and its own class.
5. **Report.**
   Every `pr.auto_merge` row of such a link carries `change_class`, so the task's audit names the class of the merge;
   after the merge the device posts one comment on the pull request with the merge account that names the class and
   the head.

## Owner decision of 2026-12-14: merge by default

The owner's words: "du musst sicherstellen dass das vom agent hub gemacht wird, wenn du es machen musst ist es ein bug!"
Finished pull requests (#1181, #1196) stayed open, and a person merged them with `gh pr merge --squash --match-head-commit`.
That was a bug, not a missing feature: the hub merges every finished pull request into `develop` by itself, by default, without a switch.
This addendum replaces the opt-in of §1, §8 and §9 decision D2 and the class gate of the addendum above; everything else of this ADR stays.

### Three causes of the bug

1. A link was a candidate only with the working mode `auto_merge`, a link setting `on` or a head in a class of `.github/auto-merge.json`.
2. In a repository whose guard is removed (`a38.guard_removed`, DFXswiss/agent) the condition `guard` waited for the check run `agent/approval`, which the gate did not post; the status `agent/migrations` was missing as well.
3. The device merged with the method `merge`, and the ruleset of DFXswiss/agent allows only a squash, so GitHub refused the call (405).

### The rule

A pull request of a watched link into an allowed base (`develop`) is finished when, at exactly its current head:

- a Review 1 comment the A38 guard counts names exactly that head and reports the integer defects 0 (`review1` clean; a comment of an older head is `missing`, also with only Markdown changes after it, addendum of 2026-12-15 below);
- a Review 2 comment the guard counts names exactly that head and reports the integer defects 0 (`review2` clean; `one_review_authors` waives no Review 2 for a merge, addendum "no merge without Review 2" below);
- every check of the head and of GitHub's merge commit ran and concluded `success` - skipped, neutral and cancelled fail except the documented skips of the addendum of 2026-12-15 point 2, and a head with nothing but those and the verdicts never passes - with the light checks of the trusted `lifecycle` included (`platform-pr-check`, addendum of 2026-12-15 below);
- GitHub reports it mergeable and clean, it is no draft, no person holds it as a draft, and no `CHANGES_REQUESTED` is current;
- its title and text keep CONTRIBUTING.md "Pull request text" (`wording`, the reason `pr_text`);
- GitHub allows a merge commit or a squash on the base (`merge_methods`, the reason `merge_method`);
- every other condition of §3 holds (merge criteria, the extra conditions of the link).

Then the hub orders the merge at once, with the head and the method in the attempt, through the workgroup's merge account (D4).

### What changes

1. **Every link is a candidate.**
   A link whose setting is `inherit` is a candidate on every head, with or without the task's mode; its head's class is still reported, for the audit only.
   The setting `off` that a person sets is the explicit opt-out.
2. **The workgroup switch is an emergency stop.**
   Without a row the switch is on; the merge account stays required, so a workgroup without one shows `no_merge_account` on its links and merges nothing (fail closed).
3. **The gate's verdict.**
   A present `agent/approval` that is not `success` holds the merge.
   A missing one holds nothing in a repository whose guard is removed (`guard_source` `approval`), because the hub checks Review 1 and Review 2 itself.
   A missing commit status of a guard workflow still holds the merge.
4. **The migration status.**
   The CI controller posts `agent/migrations` on the open pull requests of a base that declares `.agent/migrations.json` (`agent_runner.ci.controller`, step 5).
   A missing status passes only when the head changes no `.sql` file of a declared series (`migration_files` false); the attempt runs the migration check against the base's tip right before the call anyway (ADR-855).
5. **The merge method.**
   The device measures the methods GitHub allows on the base: the repository's `allow_*` settings and the `allowed_merge_methods` of every `pull_request` rule active on the base.
   A `merge_queue` rule active on the base allows no method: GitHub refuses a direct merge call there ([ADR-1471](1471-a-merge-queue-on-develop.md) section 3).
   The hub chooses a merge commit when allowed, else a squash, never a rebase, and sends the method in the attempt; with neither the hub orders nothing.
   For DFXswiss/agent that is a squash.
6. **Missing light checks.**
   When a head with a clean Review 1 has no run of a workflow the lifecycle requires (`light_missing`) and no check is red but the verdicts on A38, the hub orders the device once per head to start the CI gate of ADR-902 (`ci-after-review-1.yml` with the input `pr`, by `workflow_dispatch` with the merge account).
   The verdicts on A38 - the gate's check run `agent/approval` and the guard's status - stay red while a required check is missing, so the device reports a red check without them (`red_checks`).
   It records the head (`dispatched`) and merges once the checks are green; any other red check never starts it.
   A repository without that workflow is told to the task: the device's start then fails, and nothing else would show it.
   A start that fails otherwise, for example GitHub's 403 for a merge account without `actions: write`, is told to the task as well, with its code (`dispatch_failed`).
7. **Told and shown.**
   The link shows `merged` after the hub's merge, and every reason it waits for.
   The answer tells the task (`tell`): `merged` at its head, each refusal with its code, `stopped` after three refusals, and the reason that holds a head whose reviews are clean (a red check, the gate's red verdict, the migration status, a conflict, a review requesting changes, the text, the merge criteria, a protected path, no merge method).
   While a check of the head still runs and none failed (`checks_running`, `red_checks` and `workflow_red` false), the gate holds the head, so `checks` and the gate's verdict are `failure` although nothing is red: neither is told then.
   A required workflow that ended red counts as failed also without a red check of its own (`workflow_red`), and facts of a build that does not say so are told.
   So does a check that ended skipped or neutral without being a documented skip: `checks` stays `failure` there whatever the running checks bring.
   Lists of checks or workflow runs that did not read are no failure, but nobody knows whether a check is red there.
   While nothing that did read is a failure (the fact `checks_unread`), `checks` or the gate's verdict is told under a reason of its own, `checks_unread`: the hub could not read everything, the merge stays held, the hub reads again by itself, and the session looks at the checks and repairs a red one.
   It is a reason of the notice alone; the link goes on showing `checks` or `guard`.
   It is told once per head for both, however long the outage lasts, and not after `checks` or `guard` was told for that head; a failure found later at the same head is told at once.
   Another thing is a reason that is withheld: `checks`, the gate's verdict or the migrations are `failure` for something the hub did read, or could not, and that may prove harmless.
   That is a failed check that may be one of an ignored workflow, a skipped check that may belong to a workflow the base deleted, and a rule of the gate, an ignored row, the gate's verdict or migrations that did not read.
   The facts of the head name it under `checks_unread`: `true` there is the outage, a list names what is withheld (`checks`, `guard_unread`), and `migrations_unread` stays a fact of its own.
   All of it stands under names the earlier release keeps out of its facts key and reads as `true` alone, so the same head has the same facts key on both: a rollback or an upgrade orders no refused merge again and takes back no attempt that runs.
   Here the task is told `checks_unread` too, in place of `checks`, `guard` or `migrations`, also while another check is red, since the link shows that reason.
   Unlike an outage this can stay so for good while a real failure stands behind it, so it is bounded: the first report ten minutes after the first one that held a reason of the head back (`store.WITHHELD_S`) tells the reason in its own name.
   If it reads before, the failure is told at once.
   The hub keeps that time per link together with its head (`withheld` of `hub.auto_merge_state`, migration `20270102121141_auto_merge_withheld`), so only a new head begins another: no restart, no other pull request at the same commit, no check that runs in between, no base that moves, no notice nobody delivered and no other reason told meanwhile does.
   An outage begins no time, and a withheld reason after it has the whole ten minutes.
   The memory of what was told stays the last reason alone (`told_key`), so two reasons that take turns are told in turn, as for every other reason.
   This gives at most one notice more per head than telling every reason at once under its own name, and an outage gives none.
   The form of `told_key` does not change and a hub of the earlier release neither reads nor writes `withheld`, so each of the two reads every row of the other: a rollback repeats no notice, and that hub tells a withheld reason at once.
   Like every notice it is handed to an idle session as a prompt and starts a turn of the model.
   A runner that did not announce `notice.checks_unread` has no text for it and is told the reason the link shows: for an outage once, and a failure found later once more; a withheld reason once in all.
   A failure that did read is told at once as what it is: a check of the head or of the merge commit alone, also while the statuses of that commit did not read, a light check of the head that failed while the runs of the merge commit did not read, a failed judgement of the database change notice, or a row the pull request may not ignore.
   The gate's verdict stays `guard` where its own text names a reason no check explains (`guard_refused`): a head several open pull requests share, a conflict, changed CI workflows, or a base or source the policy does not allow.
   The hub's mirror of the check runs does not hold that text, and a verdict it answers is told as `checks_unread`.
   These proofs are for the notice alone: an incomplete list counts as unread for the merge, the facts key and every kept result.
   Own check runs of the platform whose newer green status may not have read are no proof.
   A check that ended skipped or neutral counts there as well, unless it is not required and the lifecycle ignores workflows whose runs did not read: nobody knows then whether it is one of them.
   A failed or cancelled check that may be one of an ignored workflow is withheld, and so is a skipped one that may belong to a workflow the base deleted while a read that can still prove that is missing; each holds the merge like a failure.
   A failed check that can be none of an ignored workflow is told at once: one of another app, one whose check suite is out of form, and one whose suite belongs to another workflow by the runs of the head that did read, also by a run of another pull request.
   Every answer that no later build can change at this head and base decides at once whether the base deleted the workflow, and a skipped check it does not leave out is told as a failure (`hubfacts._place`, with the table of all causes).
   After an answer that did not read the build asks nothing more for this, as before (`hubfacts._left_out`), so a failure only a later answer would prove is withheld until the missing one reads.
   Such an answer is a pull request that changes the workflow itself, 300 files or more in the pull request or its comparison, a listing of the workflows GitHub does not find twice, a check run without an ID, and a workflow run without a check suite, an ID or an attempt.
   A comparison, a list of jobs or of workflows, or a trusted configuration that answers but proves nothing, that GitHub refuses or that is over the size limit leaves the check withheld, and the next builds ask for it again.
   Such a build comes early only for a failure that passes by itself and for a comparison or a list of jobs that proves nothing.
   This settles only whether the base deleted the workflow: while the lifecycle ignores workflows and the workflow runs did not read, a skipped check that is not required is part of the outage, also with 300 files or more.
   A required workflow whose only run on the head had no job proves no failure beside a list that did not read, so it is withheld.
   The facts say so for as long as it is so and keep no time: the notice alone ends the doubt.
   `tests/platform/hub/automerge/test_unread_states.py` holds the table of every read and every way it fails, with what the task is told and when, and compares every short sequence of reports with what the release before told.
   A rule of the gate or an ignored row that did not read is told only once no check runs any more, since the gate holds the head until then anyway.
   Facts a build of an earlier release kept do not say whether a `failure` is withheld (they lack `checks_unread`): it is held back in silence until the next build of the head, which is due within eight minutes anyway, and at most for the same ten minutes.
   This changes only the notice, no merge condition.
   No time bounds the silence of a running check: while it never ends, the task is told nothing of `checks` and the gate's verdict.
   A check that fails is told at once, also while others run, and a head still held when nothing runs any more is told as well.
   The device writes that notice and hands it to the link's live session as a notice of the platform; this builds the notice that §10 point 8 listed as open.
8. **Ready.**
   A finished pull request often stays a draft (#1195), and a draft is never merged, so its task was never told either.
   When a candidate misses only that it is a draft - no person's draft hold, Review 1 and Review 2 clean on the head, no red check but the verdicts on A38, no fork, no release, no protected path, a valid text and a merge method -, the hub marks it ready for review once per head (`conditions.ready_wanted`, recorded as `readied`).
   Since ADR-1939 (WP-29b of ADR-1932) the hub writes it itself: it records its own `ready` intent of the mode `hub` for exactly the head after its own Ready rule allowed it, its job `prflow.ready` writes `markPullRequestReadyForReview` with the organization's `pull.lifecycle` writer of the coordinator role
   (`prflow.live.OrgWriters`, never the merge executor's `merge` token), and the task is told (`readied`).
   A hub Ready that ends without the write is told as `not_ready` and wanted again, at most three times per head (the
   third told with the reason `stopped`); one that failed for a reason that passes by itself is none of the three ([ADR-1939](1939-the-hub-decides-and-writes-ready.md) section 2).
   Where the hub has no writer for the organization, a runner of version 7 or later without `ready.hub` still gets the order of before and judges it with its own rule, which takes the hub's Review 2 model.
   A runner with `ready.hub` writes nothing, and a runner below 7 or of an unknown version gets no order (ADR-1932 as amended by #2104, `automerge.store.orders_ready`).
   For both the head stays marked readied and `not_ready` with `ready_writer_unavailable` is audited once per head (told only to a device with `ready.hub`): a person marks it ready, or the hub writes it once it can.
   Before ADR-1939 the hub ordered the device, which ran the Ready rule of ADR-1298 itself and wrote the mutation with the merge account.
   What may still be missing then is only what a draft cannot have: its light checks, the gate's verdict on them, GitHub's mergeable state, and the criteria and conditions that depend on them.
   The next report shows a pull request that is no draft, so the light checks are started as in point 6 - the CI gate of ADR-902 starts no check of a draft without the label `ci`, but one of a pull request that is ready - and the merge follows once they pass.
   A person's draft hold (`held`, `pending`, `unavailable`) always blocks the Ready step.

### What still stays with a person

- the release pull requests and every base of a release rule, `staging`, `main` and a default branch that is no allowed base (§2);
- every release, whoever asks: the hub refuses `github.merge` of it with `merge_release_base` and never orders an attempt for it (addendum "github.merge refuses every release" below);
- pull requests from a fork (D3);
- every pull request that changes a protected path of §4, this addendum's own files included;
- a link a person set `off`, and every link while the workgroup's switch is off or no merge account is named;
- a head whose merge GitHub refused three times (`stopped`), until a person sets its auto-merge again or a new head comes.

### Not built

- A workgroup without a merge account is shown `no_merge_account` on its links, but no task is told: without the merge account no device reads the facts that would show a pull request finished.
- An answer that orders the start of the light checks and is lost is not repeated for the same head; a new head, or a person who starts the gate by hand (`gh workflow run ci-after-review-1.yml -f pr=<n>`), goes on.
- The hub orders the start of the light checks once per head and never again for the same head, also when the device's call failed; the task is told the failure (`dispatch_failed`, `no_workflow`), and a new head or a start of the gate by hand goes on.
  The Ready step is the hub's own write since ADR-1939 and is bounded at three attempts per head instead (point 8).
- When a link moves to another device while its attempt's outcome is pending, the new device records the attempt `outdated`, and the hub's `settled` then answers the old device that it no longer awaits the attempt.
  A merge the old device carried out for that attempt therefore gets no `pr.auto_merge` row `merged`.
  Closing the gap needs the hub to take an outcome from a device the link is no longer assigned to; that is its own pull request.

## Addendum of 2026-12-14: github.merge refuses every release

The release pull request #1223 (`develop` → `staging`) was merged by the platform's GitHub identity, although only a person merges releases.
§2 kept the hub's auto-merge away from release branches, but the operation `github.merge` of a session had no such rule.
The owner ordered that the platform refuses every such merge.

1. **The rule.**
   The hub refuses `github.merge` of a release with the operation error code `merge_release_base`, because a person merges releases.
   A release is a pull request whose base is `staging` or `main`, or one whose head is the branch `develop`, `staging` or `main` of the same repository, into any base.
   Branch names compare without case.
   A head of that name in a fork is no release of the repository; a head whose fork was deleted names no repository and is none either.
2. **The hub decides, the device measures (ADR-820).**
   The rule uses the mechanism of the label `ci` ([ADR-983](983-label-ci-only-after-a-defect-free-review-1.md), `agent_hub.operations.labels`).
   The hub names the release branches in its device state (`limits.release_bases`, `limits.release_heads`, `limits.api` 5, `agent_hub.operations.releases`).
   The runner's pre-check reads base, head and the head's repository at exactly `head_sha` and names `merge_release` `{base_release, head_release}` in the registration; it refuses nothing itself.
   The hub refuses before anything is forwarded to a device (check H3c): a fact that is not `false`, also one that could not be read, is `merge_release_base`, and a merge without `merge_release` is `rights_denied`, a code every runner knows.
3. **Right before the merge call.**
   The executor reads the pull request again and merges only while base, head and the head's repository are the ones its pre-check read and the hub checked; otherwise the operation fails `merge_outdated`.
4. **Auto-merge.**
   The hub's attempt never orders a release: besides `base_release` (§2) the device reports `head_release`, measured against the same names, and the hub's reason `release_base` holds every head that is not `false`.
5. **Older guests.**
   A guest without the change `MERGE-RELEASE-BASE` gets `rights_denied` with the same message (`contracts/changes/MERGE-RELEASE-BASE.md`).
6. **What it does not cover.**
   The rule binds the platform's operations only.
   A token a person puts into a work VM (`gh pr merge`) is outside the platform; GitHub's own branch protection of `staging` and `main` is what stops it.
   `github.create_branch`, `github.commit`, `github.push`, `github.rebase` and `github.merge_base` on `staging` or `main` are refused (`branch_protected`) only where the workgroup lists the branch in its protected branches, and otherwise only GitHub's own protection stops them ([ADR-079](079-no-approval-as-precondition.md), protected branches and A17: no platform default).

## Addendum of 2026-12-14: no merge without Review 2

[ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) (decision of the owner of 2026-12-14) changes points 2 and 3 of section 3 and the fact `review2` of section 10.
`one_review_authors` of `.github/pr-guard.json` waives no Review 2 for a merge: for such an opener without a second run the fact `review2` is `missing`, and auto-merge does not merge.
Where the approval policy names `review2_model` for the base, a Review 2 of another model is `missing` too.
Right before the merge call the attempt applies the review rule of every merge (`agent_runner.github.review_rule`) and refuses with `rights_denied` and `review_rule=<code>`.
The word `waived` of an older runner no longer lets a head merge.
Added on 2026-12-30: `docs/a38.md`, "Which reviews Ready and a merge need", alone says which reviews a merge needs, whether it waits for Review 2 and what decides it.

## Addendum of 2026-12-15: two reviews on the head, checks that ran, a row for every merge

The hub merged DFXswiss/app#1983 and #2026 with only a Review 1 comment on the head and with no check but a skipped `cancel older run`, and no `pr.auto_merge` row `merged` was found for them.
The owner switched the workgroup's auto-merge off; it stays off until a person switches it on after this rule is released.

1. **Review 2 on exactly the head.**
   `review2` is `clean` only for a counted second-run comment whose block names exactly the head and reports the integer defects 0 (`agent_runner.github.automerge.judged`); a second run of an older head that the guard lets cover the head is `missing`, and so is a `defects` that is no integer.
   `review1` is judged the same way.
   `waived` never passes: `one_review_authors` waives no Review 2 for a merge (addendum "no merge without Review 2" above, ADR-1153).
   The exact head and the integer defects 0 are one rule for every merge: the review rule of `github.merge` (`review_rule._counted`, with the model the base names) applies them to Review 2, and auto-merge takes its `review2` from that rule (`automerge.review2_of`), so `github.merge` refuses a Review 2 of an older head (`review_head_mismatch`) or with `defects: false` (`review2_missing`) as well.
2. **Checks that ran and passed.**
   `checks` is `success` only when every check run and status of the head and of GitHub's merge commit ran and concluded `success` and what the trusted lifecycle requires ran on them and passed (`ran_state`).
   Skipped, neutral, cancelled and every other conclusion fail, except the documented skips, which are left out (`documented_skip`).
   Left out are only the runs of the workflows the trusted `.github/pr-guard.json` lists in `lifecycle.ignored_workflows`, matched by their check suite whatever their conclusion (`ignored_suites`), and, for a run without a check suite, the cancellers' skipped `nothing to run` job of ADR-957, plus the placeholder of a matrix job that never expanded.
   Since 2026-12-29 such a run is left out also when GitHub links it only to another pull request, for example one stacked on this branch, because its check run stands at the same head.
   Since 2026-12-31 a skipped run of a workflow the base no longer has is left out as well (addendum of 2026-12-31 below).
   A required workflow still needs a run that GitHub does not link only to others.
   A head with nothing but such runs and the verdicts on the pull request (the guard's status, the gate's check run, `agent/migrations`) is `none`, which never passes.
   Workflow runs that do not read keep `checks` `failure`.
   The light-check rule of every merge (`checks_rule`, ADR-1153 decision 10) holds the head as well (`light_passes`); it judges the newest run of each light check, while `ran_state` judges every check that ran.
3. **Every merge writes its row.**
   The hub writes the `pr.auto_merge` row `merged` for the merge of the attempt it ordered last for the link, also when its state no longer holds that attempt; a merge of an older attempt or of one it never ordered for the link changes nothing, and a repeated report writes no second row.
   The hub knows that attempt from the link's own state row (`ordered`, the attempt it last ordered, migration `20261214182732_auto_merge_finished`), never from a read of the audit, so the report stays within 100 ms (ADR-1191 §6).
   The device reports a merge call whose answer was lost or out of form (a timeout, a `5xx`, an answer without `merged`) as `merged` once GitHub reports the pull request merged at exactly the ordered head, and never as `refused`.
   The read right after such a call decides only a merge: when it finds none, the attempt's row keeps no outcome (`UNSETTLED`), because GitHub may complete the merge moments later.
   A later round settles it (`outcome_of`): `merged` when GitHub then reports the merge at the ordered head, else `outdated` with the code `upstream_error`, and the hub decides the head again.
   The hub counts such an `outdated` against the head like a refusal, so a GitHub that keeps failing the merge call stops the link after three attempts (`stopped`, the task told) instead of an order every round.
   That holds for a device's attempt alone; one the hub's executor carries out waits between its writes and is not counted (section 10 point 6).
   A merge settled `merged` on a later round writes its `merged` row, but the device posts no class comment of the addendum on Markdown-only and tests-only pull requests for it, because the facts the merge call was made on are gone by then.
   Its row carries `change_class` only when that round's report still carries facts with the class.
   The later round is the device's next report on the hub's next order, so the hub and the pull request decide, never a timer of the device (ADR-820).
   A merge of another head is no outcome of the attempt.
4. **Tests.**
   `tests/platform/hub/automerge/test_production_defects.py` reads the facts of such pull requests with the device's reader from GitHub's answers and reports them to the hub on a real PostgreSQL: `test_a_head_with_only_review_1_is_not_merged`, `test_a_head_with_no_check_or_only_skipped_checks_is_not_merged` and `test_every_merge_writes_its_merged_audit_row`.
   They read DFXswiss/app's real trusted file, whose lifecycle requires `pr.yml`.

## Addendum of 2026-12-15: only changes that alter nothing in production

[ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) (rule of the owner of 2026-12-15) adds a condition to section 3 for every candidate: the head is in a class the hub merges - today `tests`, with the Markdown records of `markdown`, of the trusted `.github/auto-merge.json`.
It narrows the merge by default of the owner decision of 2026-12-14: every link a person did not set `off` stays a candidate, but a head in no class waits `not_eligible` with its `class_reason`, and a person merges it.
The settings of section 1 stay as they are, and `off` on the pull request still wins.
Section 10 point 2 stays: only a link left `inherit` with its task's mode off carries `by_class`, so a link set `on` or of a task with the mode reports no class and waits `not_eligible` (`not_asked`) until the hub reads the class itself (ADR-1316, P5).
Since ADR-1316 P5 (ADR-1276, addendum of 2026-12-16) the hub builds the class of every candidate's head itself, so a link set `on` or of a task with the mode is decided by its class as well; `by_class` only makes the order name the class for the device's merge comment, and `not_asked` stays only for kept facts without a class.
Status of 2026-12-21 (WP-29a, RG-04): no device merges any more, so no order names the class and no merge comment is posted; `by_class` only marks that the link is decided by its class, and the class stays in the audit (`change_class`).

## Addendum of 2026-12-25: a label `waits-for` and an open earlier pull request hold Ready and the merge

The hub neither sets an open pull request Ready nor merges it while one of two marks stands on it (`agent_hub.automerge.holds`):

- `waits_for`: the hub keeps that it waits for a person ([ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 8; before 2026-12-27 a label `waits-for:<login>`).
- `earlier_open`: the line `Merge order` of the section `Depends on` of its text names an earlier pull request that is still open, as `#N first` or `after #N`.
  Several numbers may stand in one line (`after #1, #2 and #3`), and the repository or the address of the pull request may stand in front of the number, as may the words `PR` and `pull request`.
  Only the numbers in a row right after the word `after` or right before the word `first` count, so a second order in the same line repeats the word (`after #1, then after #2`).
  The answer may go on in the lines below its item, as GitHub shows a wrapped item.
  An order denied with `not`, `never`, `does not come` or `not necessarily` right before the word, or with `not` or `never` before `#N first`, holds nothing.
  At most 20 numbers count; the own number, a pull request of another repository and an answer that starts with `none` hold nothing.

Both are conditions of section 3 for a pull request into a base the hub merges into, right after `closed` and before `draft`, so the card of a held draft names what it waits for.
They hold every way the hub takes: its own merge, a person's merge order, a merge request of a person or a session to the hub, and every Ready the hub writes, also one a session asks for (`ready_rule=waits_for`, `ready_rule=earlier_open`).
A merge on the release path and a direct merge into `main` keep their own rules and read no hold; a Ready a session asks for is refused there as well.
No comment is read for them.

**When the hold ends.**
The statement that decides reads both from the hub's own rows, so a hold ends by itself: once a person ended the wait, and once no named pull request is open any more.
An earlier pull request that was closed without a merge holds nothing: it may never be merged, and a hold on it would never end.
Reopened, it holds again.
A number the hub keeps no pull request of holds nothing.
Two open pull requests that name each other, or a longer ring, hold all of them until one text changes; no merge passes that hold.
Amended by #4711: while the hub leads them, one of them gets the job to correct its text ([ADR-3371](3371-a-finished-pull-request-names-what-holds-it.md) point 5).

**What follows from it.**
The wait is a row of the hub, so its end counts at once; the numbers are a kept fact of the text (`after_pulls`), so a change counts with the reader's next read of the pull request.
Facts built before this change name no number; they are built again within ten minutes (`hubfacts.MAX_AGE_S`).
While a hold stands, auto-merge starts no missing light checks of the head either; the start from a Review 1 record is unchanged.
Outside the core repositories the same two holds count, the wait by the hub's row and the numbers by the hub's own read of the pull request; there an earlier pull request holds only while the hub keeps a row of it, and a quiet pull request is read every half hour, so its hold may end that much later.
There the hub asks for the merge of a head once: a hold that appears between that request and the write ends the request, and a person merges that head after the hold.

## Addendum of 2026-12-26: the hub merges by itself only the pull requests of an admin, and those at once

The owner, 2026-12-26, verbatim; the first sentence quotes the rule of 2026-12-24, and a name is replaced by its role in brackets:

> - Einen Entwurf nimmt der Hub erst heraus, wenn keine Session mehr daran arbeitet.
> das ist falsch, sobald review 2 ohne merge blockierende mängel ist soll direkt gemerged werden, wenn der pr von mir kommt.
> wichtig: das gilt für alle repos, auch für agent: das automatische mergen gilt nur, wenn der pr bzw die dazugehörende session von mir erstellt worden ist oder von [dem anderen Admin] (der auch admin ist)
> es gilt nicht für tasks und pr von [einem Mitglied]

**Whose pull request it is** (`agent_hub.automerge.admins`).
The new condition `not_admin` holds a pull request that comes from no admin of the organization.

- The task that created the pull request counts (`hub.core_pull_task`, role `created`): its person must be an admin of the organization of the pull request.
- With several creating tasks, each of them must be an admin's.
- A task that adopted, pushed, rebased, resolved, reviewed or asked for the pull request does not make it an admin's, and neither does a title: everybody can write one.
- Without a creating task it is no admin's: the hub keeps no record of which GitHub account belongs to which person, and the author GitHub shows is often the App or a shared account, which say nothing.
- The role is read from `hub.org_member` in the statement that decides, so a role given or taken counts at once; no name and no login stands in the code.

**What it holds.**
The hub's own merge and its own Ready, in every repository, DFXswiss/agent included: by the switch `hub_self_merge`, by the setting `on`, by the working mode `auto_merge` and by a class.
It is the first condition on the facts of a head, so the pull request's page, the agent tool and the audit name it at once, together with who can merge.
The start of missing light checks and the notices about red checks stay as they are for everybody; the task is told `not_admin` once per head when nothing else holds the head any more.

**What stays possible.**
A merge order lifts the condition, because only an admin sets one (ADR-1433).
A request under a merge grant (ADR-1905) and a Ready a session asks for are decided as before.

**A Ready the hub already recorded** (added on 2026-12-27).
The job that writes it asks again before it claims the Ready and once more under the lock of that claim: when the role was taken or the merge order ended meanwhile, the Ready ends `stale` and is not written.

**At once.**
The rule that a draft waits while a session works on it is gone (`selfmerge.worked_on` is removed): the two reviews name exactly the head, and a new commit starts the conditions anew.
Everything else holds unchanged: the checks, a conflict, a change request, the protected paths, forks, `off`, a person's draft hold, `waits_for`, `earlier_open` and the freeze.

**Outside the core repositories.**
The merge reads the creating task from the rows its session wrote (`hub.pr_link_pull`, `hub.pr_involvement`) and keeps `held:not_admin` for every other pull request.
At least one of these rows must be named by a device: a member may name the pull request of a link by hand, so such a name alone proves no creation, but it still counts against an admin (added on 2026-12-27).
There a draft still leaves draft only when a session asks for it.

Reads: index probes on the rows of one pull request, in the statements that decide already (ADR-1191).
Data: hub migration `20261226091500_auto_merge_not_admin` adds the reason to the reason check; no row changes.
There is no new feature switch, since the owner asked for none.

## Addendum of 2026-12-28: the owner's pull requests are merged at once, without any further hold

The owner decided on 2026-12-28 that the hub merges every finished pull request at once when the conditions of the merge hold.
A pull request the owner opened, or that a task the owner started opened, is merged at once without any further hold, unless the owner ordered otherwise.
Workflows, CI rules and the guard's configuration make no difference for it.
The owner's exact words stand in the text of pull request #3829.

**Who** (`agent_hub.automerge.owners`).
The persons this holds for are a setting of the organization, never a constant: `hub.org_merge_owner`, one row per person, set by an admin with `PUT /v1/orgs/{org}/merge-owners` or `agent-platform repo merge-owner set`, ended and never deleted.
A row counts only while its person is an active admin of the organization, read in the statement that decides.
The migration `20261228161500_org_merge_owner` names, for every organization that is not private, the person who created it, while that person is an active admin of it.

**Whose pull request** (the fact `from_owner`, read live with every decision, `holds.FACTS`).
- A task created it: every creating task (`hub.core_pull_task`, role `created`) is such a person's.
- No task created it: the author GitHub names is the account such a person confirmed as their own (`hub.github_account.confirmed_at`, the central executor opened the person's own sealed record), and no other person confirmed the same account.
- A task of a member that created the pull request through a shared account is the member's creating task, so it never counts; an account only named, not confirmed, proves nothing.
- A company account of the organization (ADR-681) is not left out by its number: its record is sealed, and no row of the hub names its GitHub account in plain text.
  The installation accounts of `hub.github_app` are no such sign, because a person's own account can be one.
  It counts only when a person confirmed it as their own and nobody else did.
  A shared account is confirmed by several persons, so it counts for nobody.
- Written by somebody else: in both ways no row of a writing role (`created`, `adopted`, `pushed`, `rebased`, `resolved_conflicts`) may name a task whose person is not such a person.
  A member's or another admin's session that pushed to, rebased or fixed the owner's pull request makes it nobody's, and it keeps the rules of the addenda before this one; a second task of the same owner does not.
  This holds in the live facts of every decision, the kept facts read with them and the merge executor's own last check (`engine._ROW` reads `holds.FACTS`), so a push between the hand-over and the write holds the request too.
- The hub's own acts for the pull request (its merge of the base, its merge) write no row of `hub.core_pull_task` (only a device's operation and a title write one, a title's without a role), so they never count against it.
- What the rows cannot see: a push that a person with write access makes directly on GitHub, outside the platform, writes no row, so such a commit still counts as the owner's.
  The reviews of the head and its checks still stand before the merge.
- Outside the core repositories only the creating task counts, by the rows its session wrote, as for an admin; a writing row of another person's task through a named link makes it nobody's there too.
- Outside the core repositories, a pull request that no platform task created and that no link names has no row of the hub at all.
  The hub cannot decide it and does not merge it at once, also when the owner opened it on github.com; a person merges it.

**What falls away for such a pull request** (`conditions.CHECKS`): `not_admin`, `not_eligible` (the class) and `protected_path`, the built-in list and the repository's `auto_merge.protected_paths` alike.
This supersedes decision D2 of §9 and the protected paths of §4 for these pull requests.

**What stays**: the reviews as the merge rule of the repository and base asks them (ADR-1153), the checks, no conflict, no change request, the text, the merge method, the workgroup's switch, merge account and criteria, never `staging` or `main` (§2), and the list of bases the hub merges into by itself (`base_not_allowed`, `auto_merge.bases`).
Every other instruction of the person stays as well: `off` on any link, a person's draft hold, `waits_for`, an open earlier pull request, a link's conditions and the merge freeze.
`base_not_allowed` stays on purpose: the owner's sentence on the guard's configuration is about pull requests that change those files, while the list of bases says where the hub merges by itself at all, as the rule for `staging` and `main` does; without it a stacked pull request would be merged into its parent's branch and void the parent's review.
A pull request from a fork stays with a person (decision D3): the light checks cannot start on a fork's branch, so its checks are never the platform's.
Other persons, other admins included, keep the rules of the addenda before this one.

**Said openly**: a session of a task of such a person can now change the gate itself - the guard, the workflows, `.github/pr-guard.json`, the driver, this ADR - and the hub merges that change once the reviews the setting asks for and its checks pass.
Between such a change and `develop` stand only the reviews the setting asks for and the checks.
Since [ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md) a change of the rules documents waits for its release here too.
The release into `staging` and `main` stays a person's.

**Without a link** (`agent_hub.automerge.unlinked`).
A pull request of a core repository such a person opened on github.com, or whose task ended, has no link auto-merge would take.
The hub's own pass (`automerge.hub_decide`) takes it with the same facts, conditions and Ready, in the organization's default workgroup, and hands it to the merge executor with the origin `owner`.
A head is asked once: after a merge, a person's cancel or a refusal of exactly the head (`store.HEAD_REFUSALS`, the distinction a link's decision makes) the hub asks nothing more for it, and a link that appears later orders nothing for it either.
A refusal whose reason passes (a new policy version, an assessment that was unavailable or failed, a switch that was off) lets the next pass ask again with the key of the next attempt, at most three requests per head (`store.MAX_REFUSALS`), so nothing loops.
A request GitHub gave no answer (`merging.requests.PASSING_ENDS`) is none of the three: the next one follows at the pace of the executor's growing waits.
A request of the hub that gave way to the merge a person asked for (`superseded`, [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4) is none of the three either and stops nothing.
Once the person's request ended without the merge for a reason that says nothing about the head, for example a grant that ended, the next pass asks again.
A pull request the pass decided without an order counts as none of this path's in its selections on the same build for 60 seconds (`unlinked.LEFT`, as `hubdecide.WAITING` lets a pull request with links wait `TRIED_SECONDS`), so pull requests that wait take no place of the decisions of a finished older one.
A write that lets a waiting link pass (`hubdecide.again`), and a change of these persons, frees them as well (`unlinked.forget`), and a decision whose read came before such a write leaves nothing alone (`unlinked._LEFT_GENERATION`, follow-up of Review 2 of #3829).
That filter is one hashed `NOT IN` that runs before the question of whose the pull request is.
Each selection reads a window of at most 25 keys of the partial index of its condition (`hubdecide.UNLINKED_ASKED_LIMIT`) after its cursor, in the order of their keys, and nothing else bounds the window.
Fresh facts of the head, read by its key, a listed repository and the filter above are asked of those keys alone, so stale facts or many pull requests left alone never make a window walk further (follow-up of Review 2 of #3829).
For each it asks first whether a link auto-merge would take is open, which ends the question for the usual pull request; each question is one probe by the keys of the pull request, and it runs without JIT compilation and with a plan of its own values on every call.
So no read grows with the number of finished pull requests, and the first call of a new connection with every cache empty stays within 100 ms.
The cursor moves past a window once the pass has gone through it, but never past a pull request of this path the pass did not decide (`hubdecide._UNLINKED_AFTER`).
A pass decides the newest builds first, but before them the one the cursor stopped at in the pass before (`hubdecide._UNLINKED_FIRST`), so newer builds that keep coming never hold it back (follow-up of Review 2 of #5035).
A short window ends the round, and the next round begins at the start, so no pull request of the owner is hidden behind those of others.
A facts build that names the pull request decides it at once in any case.
The selections are written out on their own, apart from the link path's, so a change of either path's parameters leaves the other alone.
Why such a head waits is audited `pr.merge_held` on the pull request, once per head and reason; the reason counts as audited only once its row committed, so a decision that was rolled back audits it again.
A draft the hub marks ready no more by itself names `draft_hold`, `attempts_exhausted` or `ready_final` and waits for a person (ADR-1939).
This path covers the core repositories only: outside them, a pull request without a platform task has no row of the hub (see "Whose pull request").

**After the release**: a link that waits `protected_path`, `not_admin` or `not_eligible` today is decided again by the hub's sweep with the new fact, without a new event.
Outside the core repositories, a build of such a person's pull request that is held for a person is built again once when the person was named after the build (`owners.NAMED_SINCE`, `outside_merge.BUILD_DUE`).
A build held for a person after the naming, such as a fork or a base outside the list, stays with a person and is not built again for its age.

Reads: index probes on the rows of one pull request in the statements that decide already, and per pass the statements of `hubdecide` with the bounds `SCAN_LIMIT` and `UNLINKED_ASKED_LIMIT` (ADR-1191).
Data: hub migration `20261228161500_org_merge_owner`; its seed takes the creator of each organization that is not private while that person is an active admin of it (a private organization and a creator who is no longer an active admin are skipped), and its rows have no `set_by` and no audit row.
There is no new feature switch, since the owner asked for none; there is no web page in this order, the routes and the agent tool carry the setting.

## Addendum of 2026-12-29: the exemption holds only for the owner's own heads and live authority

Review 2 of #3829 found three ways in which the exemption of the addendum of 2026-12-28 could reach a merge that is not the owner's.
The exemption itself stays as decided: `protected_path`, `not_admin` and `not_eligible` fall away for such a person's pull request, and every other condition of the merge stays.
It reaches only a head the hub's own records prove to come from such a person's task, and never drops a condition.
Where the hub holds no such proof, the rules that hold for everybody else apply, with the reason those rules name, and the hub decides again by itself as soon as the proof arrives.

**The content of the head is proven to be the owner's** (`agent_hub.automerge.heads`, `owners.HEAD_OWN`, table `hub.core_head_write`, function `hub.core_head_chain`).
A device registers the pull request of a push or rebase only once it found it, and that of another task only after two days (`RESOLVE_WINDOW` of the runner).
A write that never reports its end - an offline device, a stalled outbox, an operation that ended `failed` or `expired` after its push reached GitHub - is never registered at all.
So the absence of a record of somebody else proves nothing, and the exemption rests on a positive proof instead.
What is proven is a statement about content, not about the sequence of the branch's heads: every commit reachable from the head and not contained in the repository's default branch was made by a task of the owner.
At every push the runner walks all parents from the head down to the default branch as GitHub has it, over the Git protocol, which costs nothing of the REST quota (ADR-370 addendum of 2026-12-26), and only where the protocol does not answer over GitHub's compare from the default branch.
The protocol gives the default branch's head, then the commit graph, answered only when every commit ahead and each of its parents is known; a commit the graph cannot place below the default branch counts as ahead, so the walk may find more boundaries than the compare, never fewer.
The walk passes over the task's own commits (`results.own_commits`, read from this device and the hub's attested results, so it survives a restart of the runner and a replacement session), and names every commit where that stops (`boundaries`, at most four).
It names none - no proof - when neither way answers in full, the head is more than 250 commits ahead, the head itself is not one of the task's own commits, or more remain.
The `succeeded` transition carries them (`written`, 03-api.md), and the hub keeps them in the same transaction as the operation's end.
The device reads the hub's list of core repositories for it whenever its own is older than five minutes, waits at most two seconds and asks no more for a minute after a failure; it names no repository outside the list in the clear (ADR-650).
Without the hub's answer it names no head and never takes an older list, so a repository the hub unlisted meanwhile is not named in the clear.
The repository is the one the write moved: a write into a fork names the fork, so a branch of a fork that bears the name of the owner's branch is no write to that branch.
The model of `written` and the table count the branch in characters alike, so every name the hub takes it keeps, and the row never rolls back the operation's end.
`hub.core_head_chain` proves a head when a row with boundaries names it and each boundary is itself a proven head, at most 200 heads; in a core repository the exemption holds only while every task of those rows is such a person's and no task of anybody else wrote to the branch since two days before the pull request was opened.
A row that names its own head as a boundary, or a boundary its proof already rests on (a cycle), breaks the proof; two heads that rest on the same proven head are no cycle, and a head reached on two ways counts twice toward the 200.
A commit of anybody else therefore stops the proof wherever it sits: put on the owner's branch and built upon, also when the branch was forced back or deleted and recreated afterwards, brought by a branch created from another branch, or the second parent of a merge commit.
A merge of the default branch by the owner's task keeps the proof, since the default branch's commits are not walked; a second task of the owner builds on the first one's proven head.
The account that pushed decides nothing: the platform's sessions of several persons push through the same installation and company accounts, so every row names the task, and the push events of `hub.gh_pull_event` are no proof either way.
A member's modified runner can name any branch and boundaries in `written`, but the row stays under that member's task, so it only adds a write of somebody else, which fails closed.
A new row has auto-merge decide the pull requests of its repository again after the commit (`hubdecide.again`), so the proof needs no person and no further device.
The merge is written for exactly the decided head (`sha` of GitHub's merge), so a head that moved meanwhile is never merged under the proof of the one before.
The hub cannot compare a row with the operation's own parameters: they reach it sealed; the device takes repository, branch and head from exactly those parameters and the result, and the hub keeps a row only for a listed core repository of the operation's own organization and under the operation's own task.
Outside the core repositories the exemption never holds: the hub keeps no record of the heads a branch had there (`hub.pull_record_pull` names only the newest head and the task of its registered write), so it cannot prove that nobody else committed below the present head.

**A rewound or replaced default branch ends the proofs measured against it** (finding 3 of Review 2 of #4172, table `hub.core_default_head`).
Superseded for how the hub knows the default branch by the addendum of 2026-12-30 below: GitHub's answer decides, no line; this paragraph and the next two keep the record of why.
The boundaries are measured against the default branch as it was at the push; a forced update or a new default branch can take commits out of it that the walk passed over.
So the walk names the default branch's head it passed over (`base_sha`, the push result's `base`), and the hub keeps the line of the default branch; within a line every counted head is an ancestor of the newest read one.
A row counts as proof only while its `base_sha` lies on the current line, so the exemption breaks (fail closed) and the owner's task's next push proves the head anew.
The time of a row decides nothing: a walk against the old branch whose report reaches the hub after the rewrite was delivered (an offline device, a stalled outbox) stays outside the line.
A comparison of times could not tell that case, since the hub learns of the walk only from that report, so the head the walk was measured against is needed.
A head of the default branch counts from the hub's read that found it (below); a row without `base_sha` (a runner from before, every row of before) proves nothing.

**One rule kept the line** (Review 2 of #4414 and Review 1 of #4440, hub migration `20261229214500_core_default_head_confirmed`; superseded by the addendum of 2026-12-30, hub migration `20261230100000_core_default_ancestry`, which reads none of it).
Review 2 of #4440 found that the rule below did not hold as written: the chain exception counted heads no read had found, rows of the hub of before made a false line, a gap was judged by GitHub's clock, and a repository created again inherited the line.
The first version began a new line with any delivery that did not continue the newest row: after a forced push from B back to A, a delayed delivery C->B began a line at B, a head the branch no longer had, and a proof measured against B counted again.
The second let a delivery continue a line read-confirmed before; a late delivery whose `after` had been rewound meanwhile then extended it (Review 1 of #4440: a stale answer confirming a late delivery's head, and GitHub's `pushed_at` against the hub's clock plus 10 seconds).
The rule then: **a head counts only when the hub's own read found it, or a later head of a chain of plain pushes from it, on the default branch, with the repository's newest row still the newest under the lock; a delivery alone never makes a head count, and any doubt about the order ends the line.**
The read decides at once when it found exactly the head of a waiting newest row of the line.
When it found exactly the newest head of a chain of plain pushes from a doubt's head, it decides once it began at least a minute (`heads.STALE_S`) after that doubt, otherwise only when it began at least a minute after the newest row.
A delivery keeps the line, its head waiting (`read` false), only where it is not forced, leaves a head, starts exactly at the head of the newest row of a line of the branch the repository names as default, and GitHub's time of the push (`repository.pushed_at`) is newer than the newest one the line knows (`stamp`; a tie is no newer).
Everything else ends the line with a row in doubt: a forced push, a deleted branch, one that starts elsewhere, one without a time or with an older one, the first push after the default branch changed; one known to be out of order (no time, or older than `stamp`) names no head, so no read can take its head for the newest one.
The line also counts no more while GitHub's list of deliveries names a push of the repository the hub never stored since a minute before the line's newest read began (`hub.gh_delivery_gap`, as the mirror's readers ask it), and when the hub's read names another default branch than the newest row, so a branch switched away and back again is in doubt too.
Heads are counted only by the existing background read (`reader.reconcile`, whose answer also names `repository.pushedAt`, the read's `stamp`); no new GitHub request is added, neither in the merge path nor by the executor (E-93).
In doubt there is no exemption: the pull request falls back to the workgroup's rules and never merges on a doubtful proof.

What the read decides, under the repository's advisory lock, which every delivery holds until its own transaction ends, so the IDs follow the commits.
The read keeps the ID of the newest row before it asks GitHub; it decides nothing when another row came in since.
When the newest row is a waiting row of the line and the read found exactly its head, it decides at once: the answer then reflects at least the newest delivered push, and every row of the line before it is a plain push and its ancestor (Review 1 of #4440 at 6339649d: with the minute counted from every push, pushes less than a minute apart let no read count a new head while they lasted).
Otherwise it decides only when it began a minute after the newest row, and a read within that minute writes nothing.
It found the newest row's head on a line: the same line goes on, and every waiting head before it counts with it.
It found the head of the line's newest row, read or waiting, while only doubts followed that row that each came from a plain push delivered out of order and named no head (`clean`: a late or repeated older push, a second hook's late copy): the same line goes on, its waiting heads counted.
A plain push from the head of the line's newest row after such clean doubts waits on the same line without a read row (`checked` null), so a train of pushes survives a late copy and nothing counts until a read finds its head.
The newest row is another doubt and the read found its head: a new line begins there (two observations agree).
It found another head, also while the line holds: a row in doubt with that head, which ends the line (a lost delivery of a forced push) and which the next such read confirms.
Every head of a line is an ancestor of the head of the line's newest row.
A line begins with one read head, a waiting head is the result of a plain push from the head of the line's newest row before it, a read row is written only at that head, and a clean doubt names no head and moves no row of the line.
So a read that finds the branch at that head proves every head of the line still in the branch.
A delivery whose `after` was already rewound, however late, early or skewed its `pushed_at`, therefore never extends a confirmed line: it waits for a read that will not find it, which then ends the line, or ends the line at once.

The rule rests on three assumptions; when one fails, a proof can count against a head the branch no longer has until the next delivery or read ends the line.

1. GitHub's answer reflects every ref update committed more than a minute before the read began; the read's start and every row's time are the hub's clock (`at`, never older than the newest row's), so no clock of GitHub enters the decision.
   A read that finds exactly the head of a waiting newest row needs no such margin: that head cannot be in an answer older than its push, a line begins again after a forced push only with a read a minute after its delivery, and a push not yet delivered is assumption 3.
2. A push GitHub delivers with `forced` false moved the branch forward (its `before` is an ancestor of its `after`).
3. A push whose delivery is late or lost is found by the next read that begins a minute after it, or by the ledger of lost deliveries; until then the line holds as before the push, which for a forced push is the window in which a proof against the rewound head still counts.

GitHub's `pushed_at` (its clock, and the repository's newest push to any branch when the payload was built) is no longer relied on: a skewed or late value only turns a waiting head into a doubt or a doubt into a waiting head, and neither counts.

The doubt ends by itself, without a person and without a new push.
An ordinary push keeps the exemption at once: the heads counted so far stay valid.
With deliveries in order and correct answers its own head counts with the read its delivery queues, seconds after the delivery, together with every waiting push before it on the line, however dense the pushes.
When that read is overtaken by the next delivery, missed or delayed, the head counts at the latest with the next read that runs: the read of the next push, which finds the newest head and counts every waiting head before it, or the next periodic read (`reconcile_seconds`) after the last push.
The generated trains of the tests (pushes 5, 30 and 60 seconds apart for 30 minutes, every 7th read overtaken, every 11th missed, every 13th delayed, a periodic read every minute) count every head with its own read within 2 seconds of its delivery, and every other one with the next read that runs.
That was at most 12 seconds after its delivery with pushes 5 seconds apart, 32 seconds with 30 seconds and 2 seconds with 60 seconds (the periodic read came first), never later than two intervals plus 2 seconds or the next periodic read.
A gap, a late or repeated delivery of an older push, and a second hook's late copy end the line until a read that begins a minute after the newest row, which lets the same line go on when it finds the branch at the head of the line's newest row, so the proofs measured against earlier heads count again; a train of pushes from that head goes on through such a doubt and counts with its own reads.
A forced push, a deleted or switched branch, a delivery that starts elsewhere or names another newer head, and a read that found another head begin a new line: the proofs measured against heads of the old line drop until the owner's task pushes again.
After such a doubt that names a head, a plain push from exactly that head with a newer time begins a chain (`line` the doubt's ID, neither `read` nor `clean`), and each further plain push with a newer time from the chain's newest head adds to it; nothing counts on a chain (Review 1 of #4440 at 362b5d17).
A read that found exactly the chain's newest head decides once it began a minute after the doubt, no longer a minute after the newest row, and counts the chain's heads as the new line (the doubt's own head does not count).
Every row after the doubt is then a plain push chained from the doubt's head, so each is an ancestor of the head found (assumption 2), and an answer that began a minute after the doubt reflects every ref update before the doubt (assumption 1), so a head the branch had already left when the doubt was kept cannot be in it.
Beginning at once is not safe: a late, skewed delivery of a rewound push and a plain chain from it, confirmed by an answer up to a minute old, would count the rewound chain.
Nothing chains from a doubt without a head (a delivery out of order that is no clean one, a forced push or deletion with an older time): the next delivery that names a head and continues no line is a doubt with a head, where a chain may begin, so the minute counts from that delivery.
A doubt without pushes after it ends with the first read that begins a minute after it, or the one after it when that read found another head.
With pushes 5 and 30 seconds apart and a lost delivery, two deliveries in reverse order, a tie of `pushed_at` or a payload with a later push's time amid them, the train counted again at most a minute plus four push intervals after the troubled push, and every head after that with its own read.
A newly listed repository whose default branch stays quiet gets its line from its first two reads.
After the migration every repository's rows came from deliveries and look like a chain, so its first read that begins a minute after the row its line began with and finds the head of its newest row continues that line, and its heads count from then on.
After a head joined a line, the repository's pull requests are decided again at once (`heads.decide_again`).
A default branch the hub does not list (no read of its head) gets no line, as before.

Cost for the owner's pull requests: none for one whose branch carries only the owner's tasks' commits besides the default branch, including merges of the default branch and the coordinator's merges of a conflict by the task.
These heal with the owner's task's next push, because its own commits are passed over: a lost report of the task's own earlier push (the late report heals it too), a push repeated after a restart of the runner, and a push of a runner from before this change.
So do an operation that ended `failed` after GitHub moved the branch and a pull request open at the rollout, whose task's commits the hub's attested results name.
A pull request of such a person open at the rollout that is not pushed again keeps the rules of everybody else: no record of the hub names its head (parameters and results are sealed, the migration fills nothing).
These stay without proof for good, as long as the branch carries the commit: a commit no task of the owner made (a member's, one made directly on GitHub, one of the hub's write path for employees) and a merge commit somebody makes with GitHub's "Update branch".
The hub's own merge of the base is the one exception (addendum of 2026-12-31 below).
No case fails open: whatever the runner cannot walk or name gives no proof.

**Without a link** (`unlinked`, `merging.requests.owner_hold`).
A link's own conditions - required approvals, a quiet time, named checks - survive its task.
The path without a link judges none of them, so they hold the pull request with the reason `link_conditions`, at the decision and at the executor's last check, as for a merge the orchestration handed over (`COORDINATOR_HOLD`).
The executor also asks for the merge account of the organization's default workgroup and for a link that is open again: such a link takes precedence, and the request ends `link_opened`, so the link's own decision follows with its conditions.

**Live authority** (`merging.executor._owner_gone`, `owners.holds`, column `hub.merge_request.owner_exempt`).
An assessment that lifted the exemption (`Assessment.owned`) is written only while the person's authority still holds the pull request right before the write: a merge owner whose row ended, who is no admin any more, or whose present head lacks the proof above, holds it no longer.
The request keeps that it rests on the exemption, so each look at it in GitHub's merge queue asks again and takes it out of the queue when the authority ended.
Then it goes back to `queued` without an attempt, with the reason `owner_changed`, and its next claim assesses the head again under the rules of everybody else.
This holds for every origin whose assessment lifted the exemption: auto-merge, a merge order, the path without a link and the records outside the core repositories.
A request that waited in GitHub's merge queue when the column came may rest on the exemption without a record of it, so the repair migration marks each such request still waiting; its next look asks the authority again, and one the authority does not hold leaves the queue once and is assessed again.

Reads: the proof is one PL/pgSQL function, a probe of an index that carries the task and the boundaries per head, at most 200 heads.
The branch is one range of an index that carries the task, each distinct task by its keys; one probe of the request's key and one of the pull request's keys in the executor's checks (ADR-1191, `test_merge_owners_timing.py`, which also measures every other statement that asks it, and `test_outside_hub_timing.py`).
`hubfacts.kept_many` and `attention.pulls.lacks_sent` read without JIT compilation, since these probes raise their estimate over `jit_above_cost`.
Data: hub migration `20261229120000_owner_head_writes`, additive: the table `hub.core_head_write`, the function `hub.core_head_chain` and the column `hub.merge_request.owner_exempt` with the default false.
Its repair, hub migration `20261229142415_owner_head_write_repairs` (Review 2 of #4172), counts the branch of `hub.core_head_write` in characters and sets `owner_exempt` on every request still waiting in GitHub's merge queue that was enqueued before the column came.
Hub migration `20261229160000_core_default_head` adds `hub.core_head_write.base_sha`, the table `hub.core_default_head`, seeded from the listed default branches' last delivered heads, and the line in `hub.core_head_chain`; the rows of before have no `base_sha` and prove nothing until the owner's task's next push.
The line costs one insert per delivered push to a default branch and, per proof, one probe of the newest row and one range of the line (`test_merge_owners_timing.py`).
Hub migration `20261229214500_core_default_head_confirmed` lets `line` be null (the doubt), adds `read`, `stamp`, `checked` and `clean`, replaces the index of the line by one on (`repo_id`, `sha`) INCLUDE (`line`, `id`) and adds `hub.core_default_line`.
A proof now costs two probes of the newest row, one of the line's newest read row, four of the delivery gaps and one probe per proven head, however long the line grows.
A read adds one insert only when it counts a head or finds a doubt, and one primary key probe after a clean doubt; a delivery and a read each take the repository's advisory lock for the rest of their transaction.
Hub migration `20261230100000_core_default_ancestry` replaces all of that (addendum of 2026-12-30).
There is no new feature switch; the owner asked for none.

## Addendum of 2026-12-30: GitHub answers the ancestry of the default branch, the hub derives none

Review 2 of #4440 (rejected) found that the line of the default branch could still count a proof against a head the branch no longer had.
Rows of the hub of before made a false line (a late A->B and an A->C after the rewind B->A), and the gap check compared GitHub's `delivered_at` with the hub's clock.
A repository created again under its name with another GitHub ID inherited the line, and the tip of a default branch renamed to one the hub does not list was never asked.
Pushes every five seconds with answers six seconds behind never let a read match, and this decision record named a rule the code did not follow.
Rebuilding the branch's history from deliveries, clocks and rows cannot be made sound, so the hub no longer rebuilds it (hub migration `20261230100000_core_default_ancestry`, `agent_hub.automerge.heads`).

**The rule.**
A row of `hub.core_head_write` counts only when a kept answer of GitHub names its `base_sha` contained in the default branch and the chain of confirmed tips from that answer to the newest kept read is unbroken, and only while no sign that the branch may have gone back is newer than two minutes (`heads.WINDOW_S`) before that read began.
Git ancestry does not change: when a read found the base contained in its tip, and a later read finds that tip contained in the tip it found, the base is contained in that one too, whatever happened in between (the security follow-up #4457).

1. the first page of every reconciliation asks `defaultBranchRef { name target { oid } base<i>: compare(headRef: $base<i>) { status aheadBy baseTarget { oid } headTarget { oid } } }` (`heads.wanted`, `heads.Ask`) for
   (a) the tip the newest kept read found (`hub.core_repo.ancestry_tip`), and
   (b) at most `heads.BASES_PER_READ` = 16 bases without a valid answer whose time has come (`due_at`), in three turns (`heads.LANES`, follow-up of #4526, point R1):
   first the base only a push named that waited longest, then the base that waited longest of all (by the time it became due, `due_at`, or its first naming `named_at` while never asked), then the bases of the lowest open pull request, never asked and asked longest ago first;
   so bases of pushes alone never hold the proof of an open pull request (Review 2 of #4457, point 4), and bases of a lower or closed pull request that GitHub never answers never hold a higher one; a valid answer is never asked again;
   a base is wanted when a push of a merge owner's task names it (`heads.pushed`, by the same check of the task as the walk; a push of anybody else names none)
   or the walk of the open pull requests finds it (`heads.PULLS_PER_READ` = 5 open pull requests a read after `ancestry_cursor`, wrapping round, a round each time;
   at most `heads.DEPTH` + 1 = 201 probes of each one's way back, a probe that finds no row included, so at most 1005 probes a read whatever the boundaries);
   a base is contained when the status is `BEHIND` or `IDENTICAL`, `aheadBy` is 0, `headTarget` is exactly the base and `baseTarget` exactly the tip the same answer names, outside when it is `AHEAD` or `DIVERGED` with something ahead, and anything else is no answer;
   what the first page leaves unanswered the reader asks GitHub's REST compare `/repos/{repo}/compare/{tip}...{commit}` in the same read, the kept tip first when the tip moved, then the bases, at most `heads.REST_MAX` = 4 requests;
   a REST answer is contained only when `base_commit` is the tip and `merge_base_commit` the asked commit; a failed one leaves its commit unanswered and the next one is asked all the same;
2. `hub.core_default_answer` keeps one answer per repository and base: when a walk or a push last named it (`wanted_at`), the number of the lowest open pull request whose walk named it (`number`, null for a push alone) and the walk's round (`cycle`),
   the start of the newest kept read that asked it (`asked_at`) and of the newest that found it contained (`contained_at`, null after an answer outside, unchanged after no answer),
   and when it may be asked again (`due_at`: an answer of none or outside doubles the wait since it was asked before, from `heads.STALE_S` up to `heads.BACKOFF_MAX_S` = 3600 seconds, so one base GitHub cannot answer never holds the others);
   at most `heads.ANSWERS_MAX` = 4000 rows per repository stay after every trim: every read and every push that names a base remove all beyond the 4000 that rank first, those a walk named in the last two rounds, then by the lowest pull request, a push's last;
   a trim sees no row of a transaction that has not committed and no lock orders a push beside a read, so at a commit there are at most 4000 + 1005 (one read; two reads of a repository wait for each other) + one per push transaction open beside it, and the next trim removes them (Review 2 of #4457, point 6);
3. `hub.core_repo` keeps the newest kept read: the hub's time before it asked (`ancestry_read_at`), GitHub's ID (`ancestry_github_id`), the default branch (`ancestry_branch`) and its tip (`ancestry_tip`), and where the walk goes on (`ancestry_cursor`, `ancestry_cycle`);
   a read **confirms** the chain when it began after that read, asked exactly that tip and found it contained in the tip it found (or the same tip): it becomes the newest kept read and keeps its answers;
   a read **breaks** the chain when the asked tip is outside the tip it found, or it names another GitHub ID or default branch than the hub kept, or none: every answer kept before is void for good,
   from the latest of the hub's time it keeps the read, the read's own start and the start of the newest kept read before it (`ancestry_void_at`), so that an answer whose start by a reader's clock lies after the hub's time of the break - two hub processes with different clocks, or a clock set back - is void too (follow-up of #4558);
   the read becomes the newest kept read, keeps no answer and is a sign itself;
   a read that can tell neither (the moved tip unanswered by the page and by REST, a first page asked again without comparisons) keeps nothing and confirms nothing;
4. `hub.core_default_since(repo)` answers from when an answer counts: never while there is no kept read or it is of another GitHub ID or default branch than the repository has now, or began less than two minutes (`heads.WINDOW_S` = `heads.STALE_S` + `heads.SKEW_S`) after the newest sign, live gap or closing of a gap as `stored`; otherwise after the newest break;
   `hub.core_head_chain` counts a row only while its base's `contained_at` is later;
5. a sign (`ancestry_doubt_at`) only suspends the answers, it deletes none: a read that began two minutes after it by the reader's clock and confirms the chain gives every answer since the last break back;
   a sign is the time of a push to the default branch that is not a plain forward push (forced, deleted, created), of any delivery whose repository has another GitHub ID than the hub keeps,
   of a row in doubt the hub of before still writes during the rollout (trigger `core_default_head_doubt`),
   of a read that broke the chain,
   of the reader's pass, every pass of the hub's decision and the hub's Ready of a merge owner's pull request (`prflow.ready._by_admin`, follow-up of #4526, point R2) once the newest kept read began more than `heads.MAX_AGE_S` = 600 seconds ago (`heads.expire`),
   which sets the sign `heads.WINDOW_S` seconds less a microsecond before that read began, by the reader's own clock, so that read counts no more whatever the clock of the process that expires it and any later read that confirms the chain lifts it; so reads that fail or confirm nothing and a reader that stands still hold the proofs after a bounded time,
   and of every gap of a push the hub never stored (`hub.gh_delivery_gap`) of the repository's GitHub ID or of none, whatever its reason (hub migration `20261230180000_core_default_gap_any_reason`: a refusal `owner` cannot show whose delivery it was):
   live by `listed_at` from two minutes before the newest kept read on, and once the ledger closed it as `stored` also by that `closed_at`, whether the relay has handed the delivery on yet or not (follow-up of #4526, point S1: the ledger closes the gap when the redelivery is stored, before the relay hands it on);
   the deliveries that keep a sign are every delivery of every event that names a listed core repository - those of `deliveries.EVENTS` in their hand-off, every other one (a `repository` delivery of a repository created again) in the relay (`relay._signs`, follow-up of #4526, point S3) -, in a savepoint of their own, whatever their ref (a tag push of another GitHub ID too);
   except a delivery of an `app` hook while the relay hands those to no reader (`relay.APP_HOOK_HANDOFF` off, ADR-2032 S2): its installation is bound by an unverified choice, a trust boundary; and a delivery whose ID the feed had before the relay's table existed (`store.record` answers no `seq`), which the relay hands to nobody;
   a read keeps what it proved of the kept tip, the ID and the branch in a transaction of its own before anything that can fail after it: a hold of its REST compares and a first page GitHub answered in part (a null pull request node beside its error, `graphql.parse_chain`, without a confirmation) alike (Review 2 of #4457, points 1 and 3; follow-up of #4526, points S5 and R3);
   such a page reads GitHub's ID on its own, and the default branch's name and tip where GitHub answered them (follow-up of #4589);
   where GitHub also names an error of the default branch, of one of its comparisons or of no part, the page never confirms the chain: a comparison with an error is no answer, and so is every comparison where the error is of the default branch itself or of no part;
   another ID or another branch name than the hub kept breaks the chain, and so does the asked tip that a comparison without an error answers as outside;
   where GitHub names an error and gives no tip, or the default branch itself does not parse, only another ID or another name GitHub still gave breaks it and no tip is kept (`graphql.Chain.default_read`, `heads.answered` with `default` false; follow-up of #4558);
   a tip that is null or does not parse without an error of GitHub always breaks the chain (follow-up of #4731 and #4777);
   an otherwise whole first page whose default branch or its tip GitHub failed on (null beside its error) confirms nothing and keeps the stored default branch unless GitHub still names another one;
   another GitHub ID or another branch name on such a page breaks the chain (void and sign), keeps that name or the kept one and stores no tip, so the next read after the doubt starts the chain again from GitHub's answers (Review 1 of #4589);
   a default branch null without an error still breaks the chain (`graphql.Page.default_read`; Review 2 of #4558, point 3);
   the expiry locks the repositories it signs in the order of their id, as the hand-off's signs take them (`heads._EXPIRE`, `handoff.listed_repos`), so the expiry in the claim of the hub's Ready and the relay take these rows in the same order; other locks they hold are not ordered by it (follow-up of #4558; narrowed in the follow-up of #4731 and #4777).

A plain forward push voids nothing: it only adds ancestors.
Nothing is derived from earlier rows, and only the clocks of the hub's processes are compared, with their allowed difference added ("The time source").
Reads are ordered by when they began, not by when GitHub answered: a read of a repository that began before the read its row holds (`hub.core_repo.read_at`) writes neither the row nor its default branch, nor the read's error, and the reconciliation it belongs to does not end (`store.superseded`, ADR-4716 section 4; follow-up of #4731 and #4777).
A read of a pull request that began before the hub handed a delivery of it over writes nothing, and the reader reads it again instead of counting it as reconciled (`store.Written.refused`): a reconciliation's read is queued again as `reconcile`, any other read as `pull_request`.
A listed branch is not ordered by a time but by the number of its newest move, which only goes up (`agent_hub.pulls.moves`, ADR-3826, fourth amendment, point 1).
When it moved between the read's request and the write - a delivered push, also a forced one back to an earlier head, or another read's head - and the answer names another head than the row or no branch, the row keeps its head: the branch is read again, the blob IDs of its lists that the same answer named are not kept, and the reconciliation is not marked (`store.BranchWritten.older`).
A check of the head is no move and changes only `hub.core_branch.read_at`, so continuous checks refuse no reconciliation, also after a push whose delivery is late or lost (Review 2 of #4838).
A push is numbered whether the hub lists the branch or not, and also while the repository itself is not listed (`handoff._move_unlisted`).
So a base that was unlisted, pushed and listed again, or listed, pushed and unlisted again, while GitHub was asked counts as moved without a comparison of when it was listed (follow-up of #5195).
A branch that is unlisted when the answer is written takes no older head either once it was pushed: that push has its number too (follow-up of #5265).
Listing or unlisting alone moves no branch and gives no number: without a push in between the answer is still the one of the branch's head, and it is written, also to a branch that is unlisted by then.
A push to an unlisted branch that got no number, because its delivery was lost or a hub of the version before took it, is not seen at that write: the branch is listed again with the head of the answer, and the first reconciliation after that reads it as it is.
Until then no row could name the pushed head, whether the answer was written or not, so no time of the list is compared for it.
A branch listed again always gets a later `listed_at` than before, also where the clocks of the hub's processes show the same time or an earlier one, so no listing looks like the one before (follow-up of #5321).
While a hub of the version before the numbers runs beside this one (a rolling start), what it writes has no number, so an answer under way is not refused for it.
A reconciliation that GitHub answered with the branch's present head then writes that head over the older one that hub stored, and is marked.
One that GitHub answered before a push that hub took sets the head back, and a pull request read before that push keeps its older merge state as current.
The first reconciliation that began after the last write of that hub puts both right: it finds the branch at another head, which is a move, or the merge state different from GitHub's list, and reads the pull requests again.
Nothing holds the older hub back: it stops with the start that replaces it, and a fence for that minute would need a rule in the database that outlives it.
An answer that names the stored head writes as before, its checks under their own order, and the row keeps the newer time.
A read that began at the same time as the stored one still writes, so equal facts stay a write without a change.
Reads that began at the same time, or in processes whose clocks differ, are not ordered, and of two such reads the later write stands: an accepted limit, with its reason in the addendum of 2027-01-02.
A proof of more bases than one read asks is answered over several reads and keeps every answer through signs: the lowest open pull request gets at least 14 of the 16 turns of a read, so a proof of 200 bases has all its answers after at most ceil(200 / 14) = 15 confirming reads, 13 while no other base waits.
Where GitHub takes no commit as `headRef` only the at most 4 REST compares a read answer (`heads.REST_MAX`; the kept tip first when the default branch's tip moved since it was kept, then the bases in the order of the turns: the first of a push, the one that waited longest, then those of the lowest open pull request; `reader._ancestry`).
With a tip that stays, at least two of them are for that pull request: after at most ceil(200 / 2) = 100 confirming reads, 50 while no other base waits (4 a read).
With a tip that moves between the reads, the kept tip takes one of the 4 (a read confirms only with its answer), so at least one is for that pull request: after at most 200 confirming reads, ceil(200 / 3) = 67 while no other base waits (follow-up of #4558, point of Review 2);
at a reconciliation every 300 seconds that is at most 60,000 seconds or about 16.7 hours (20,100 seconds or about 5.6 hours uncontested; 30,000 and 15,000 seconds with a tip that stays), a fifth of it every 60 seconds.
Every open pull request gets its turn after a bounded number of reads (follow-up of #4526, point R1): its walk names its bases within one round, ceil(open pull requests / 5) reads;
each of them is then asked by the second turn of a read once every base that became due before it was asked - at most the rows of the repository, 4000, and at least one a read, also where only the REST compares answer, as the third of the 4 when the tip moved -, and a base that stays unanswered waits longer each time, so it goes behind;
as a time, with a reconciliation of the repository every 300 seconds (the slower period of the reader, 60 seconds the faster) and every read confirming the chain: at most ceil(open pull requests / 5) + 4000 reads;
for 500 open pull requests that is 4100 reads, 1,230,000 seconds or about 14.2 days (246,000 seconds or about 2.8 days every 60 seconds), and each read that does not confirm the chain keeps no answer, so it lengthens the wait by its period (follow-up of #4558);
a base a push names is asked by the first turn of the next read unless a base another push named waited longer.
25 open pull requests with ways back of 200 heads on distinct bases need 5000 answers, more than 4000: the pull requests are completed one after the other, the lowest first.
The ones whose bases do not fit beside those of the lower ones wait until a lower one is merged or closed, and their bases asked meanwhile are removed again by the same read; the bounds only delay an exemption, never give one.

**The time source.**
The times are the hub's (the jobs' clock), not PostgreSQL's `clock_timestamp()`, as the analysis of #4457 proposed: only the hub's clock is compared with the hub's clock, a statement of PostgreSQL's time beside the hub's would compare two clocks, and the tests order the events by a fixed clock of the hub, which PostgreSQL's time would put years apart.
The assumption that the clocks of the hub's processes do not go apart by more than a minute (`heads.SKEW_S`) stays.
A sign is kept at the clock of the process that sees it (the hand-off, the ledger, the reader, the decision), a read's start at the reader's; so every comparison of a read's start with a sign or a gap adds that minute to GitHub's stale minute (`heads.WINDOW_S` = 120 seconds, hub migration `20261230180001_core_default_one_window`).
A reader whose clock is ahead therefore never lifts a sign after less than `heads.STALE_S` real seconds (follow-up of #4526, point S2: with one minute, a reader 45 seconds ahead lifted a sign after 15 real seconds, inside GitHub's stale minute).
The expiry compares the newest kept read's start with the expiring process's clock; a reader ahead lengthens the window that remains by its lead, a reader behind shortens it.

**Where GitHub takes no commit as `headRef`.**
GitHub documents `Ref.compare(headRef: String!)` as "the head ref to compare against"; a public report of 2023 says a commit is not taken, newer ones say it is, and this repository has recorded no answer of it (only REST compares of two SHAs, which GitHub documents).
The kept tip is always asked, so it is the probe: when its comparison is null while it is the tip found, or while the REST compare of the same read answers it, the reader (`agent_hub.pulls.reader`, never the executor) asks no comparison in the first page any more for the life of the process, logged once; every read then asks the REST compare as in item 1.
The switch stays per process: without it, every first page would ask comparisons GitHub answers null.

**A first page that fails with the comparisons.**
The cost of the comparisons at GitHub is not measured; a first page that fails or times out as a whole while it asked comparisons is asked once more without them, and the REST compare of the same read asks what that left unanswered, so the reconciliation of the repository goes on.
16 bases besides the tip (a third of the 50 of before) keep the page close to the one without comparisons.

**The gaps.**
A gap counts for the repository whose GitHub ID it names and, when it names none, for every repository: the ledger's `hook` is the App's one webhook (`app:<App ID>`) and it records no name and no installation, so a gap without an ID cannot be placed, and nobody outside can make one (a push names its repository).
A gap of an ID no repository of the hub has counts for none, so a push to any repository of any installation cannot hold the owner's proofs.

**Why a field of GitHub, not a derivation.**
The hub keeps no commit graph and the rows of `hub.core_head_write` name only heads and boundaries, never the commits between them, so the commits of a comparison of the tip with a head cannot be matched with the owners' tasks.
The walk's proof needs exactly that its `base_sha` is still an ancestor of the default branch's tip, and `Ref.compare` answers that for a commit in the request the reader makes anyway, beside the fields it already reads.
GitHub's `pushedAt` is no longer asked.

**The window that remains.**
From the moment GitHub applies a step back (a forced push, a deletion, another default branch, a repository created again) until the hub commits its first sign of it: the hand-off of a delivery it can recognise, the ledger's gap or its closing as `stored`, the old hub's row in doubt, or a reconciliation that began a minute after the step back and could tell (it confirms or breaks the chain).
At the longest `heads.STALE_S` + `heads.MAX_AGE_S` = 660 seconds by the clock of the process that decides: the newest kept read began less than a minute after the step back (a later one answers it), and it holds for at most 600 seconds after that.
Once that read is 600 seconds old the reader's pass, every pass of the hub's decision and the hub's Ready set the sign, and the executor asks it itself right before every send of a merge (`heads.expire`, `owners.holds`, `executor._proof`), whether the reader runs or not (Review 2 of #4457, point 5; follow-up of #4526, points R2 and S4).
Once a sign is committed no proof counts any more; a read lifts it only when it began two minutes after the sign by the reader's clock, at least one minute in real time.
A proof measured against a head the step back took away may count in that window, as before; the merge is written for exactly the decided head.
The writer asks the authority again right before every send of the merge call and of the enqueue mutation, also after a new token or a 401, in a transaction of its own that it commits before the send (E-93: no lock across the network call, no read of GitHub).
Assumptions: GitHub's answer reflects every ref update committed more than a minute before the read began; a push GitHub delivers with `forced` false moved the branch forward; the clocks of the hub's processes do not go apart by more than a minute.
Each second the reader's clock is ahead of the deciding process's lengthens the window by one, to at most `heads.STALE_S` + `heads.SKEW_S` + `heads.MAX_AGE_S` = 720 seconds.

**Rollout.**
No row of `hub.core_default_head` is read any more, so no row of the old hub counts, whenever it was written; the table, `hub.core_default_line` and their rows stay until no hub of before runs.
The hub of before writes no answer, so a repository has no exemption until the new hub's first read of it, which gives it back (its default branch is the one the hub kept).
A forced push only the hub of before took sets the doubt through the trigger.
Hub migration `20261230180001_core_default_one_window` (follow-up of #4526) adds `hub.core_default_answer.named_at` and two indexes and replaces `hub.core_default_since` by the same name and signature, so a hub of before running beside the new one counts the stored gaps and the two minutes too: it only suspends more answers.
Its expiry sets the doubt a minute before its pass, which needs a read that began a minute after the pass now, one read more; a row it names without `named_at` waits first in the turn of the longest wait, which only asks it sooner.

**Cost.**
No GitHub request is added in the merge path or by the executor (E-93): the comparisons ride in the first page of the existing reconciliation (at most 17 instead of 50).
A read adds REST compares only for what the first page left unanswered, at most 4; a first page that fails with the comparisons is asked once more without them.
Per read: one first page with at most 17 comparisons, and at most 4 REST compares.
A proof costs one primary key probe of `hub.core_repo`, one range of the gaps by `listed_at` (index `gh_delivery_gap_listed_push`), one range of the gaps closed as `stored` by `closed_at` (index `gh_delivery_gap_stored_push`) and per proven head one probe of its rows and one of the answer of each;
a read the walk of 5 open pull requests (at most 1005 rows, whatever number of pull requests are open and however long their ways are; where rows share boundaries each row probes each of its at most four, so up to about 4000 probes of `core_head_write_head`),
with PostgreSQL's JIT off for its transaction as a guard (`heads.NO_JIT`; follow-up of #4526, point R5: the walk's plan costs about 16,500, below the default `jit_above_cost`, so JIT did not cause the one slow run of 124.8 ms; its cause is not measured, and a cold cache is no more than a guess, follow-up of #4558),
three ranges for the three turns (`_OPEN`: the bases of pushes and those of the lowest open pull request, the base that waited longest; follow-up of #4526, point R6; measured since the follow-up of #4558, two of the three scan the repository's answers) that each return at most 17 rows but step over every answer that is valid or not yet due, in the order of its turn, before they find those 17,
so each reads up to all of the repository's kept answers, at most `ANSWERS_MAX` (4000) index entries (follow-up of #4558, point a; `test_the_turns_of_a_read_step_over_the_kept_answers` prints per turn the index entries its range gave and those its filter removed, and the time),
and the updates by primary key, the insert of the found bases and one trim of the repository's rows (at most 4000 plus the ones the read added);
a probe of the walk or of the proof reads every row of its head, as many as the head was written, since the index has no `at` (Review 2 of #4457, point 7: the true cost, measured with 1000 writes of one head and with shared boundaries);
a push of a merge owner's task one insert and the same trim; the reader's pass, each pass of the hub's decision and each question of the executor one update of the repositories whose newest kept read is too old;
a delivery one update by primary key per listed repository it names (`test_merge_owners_timing.py`, also with 500 open pull requests of 200 heads each, and with heads of four boundaries each).
The tests run generated orders against a model of the real repository (`test_default_line.py`) and each finding through the hub's entry points (`test_default_line_entry_points.py`).
There is no new feature switch; the owner asked for none.

## Addendum of 2026-12-29: a head without a change is never set Ready and never merged

On 2026-12-29 the hub took #4190 and #4195 out of draft and merged them although neither changed a file.
Both held only the empty first commit of their branch; Review 1 of that commit named no blocker, and no condition asked for a change.

`no_change_yet` is a condition of section 3 for a pull request into a base the hub merges into, right after `earlier_open` and before `draft`.
It holds while the head changes no file against its base (`agent_hub.automerge.holds`).

- The reader's count of the changed files of exactly the head decides, read live by the statement that decides (`agent_hub.pulls.unchanged`); the build of the facts names it as well.
- An unknown count holds nothing by itself: the reader keeps no count while GitHub has not computed the merge state, and nothing is merged before the facts of the head are built.
- No review, no green check, no merge order and no merge owner lifts it.
- It holds every way `waits_for` and `earlier_open` hold, also a Ready a session asks for (`ready_rule=no_change_yet`), and no light checks start for such a head.
- A merge on the release path and a direct merge into `main` keep their own rules, and what a person does through their own GitHub account ([ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md)) stays possible.
- Outside the core repositories the hub's own read names it for Ready, and the build of the facts for the merge.

The card of the link and the conditions of the merge name the reason, and the planner's status says `no_change_yet` also when a review of the head was recorded before.
Data: hub migration `20261229034628_auto_merge_no_change_yet` adds the reason to the reason check; no row changes.

## Addendum of 2026-12-29: the figure "auto-merge waiting" counts what the hub can act on

A link that is not set `off` shows `waiting` with its reason, as the owner decision "merge by default" says; that stays.
The figure `waiting` of a workgroup's linked pull requests counted all of them, on 2026-12-29 also 66 links the hub knew no pull request of.

It now counts a link only while the hub can act on it (contracts/changes/PULLS-LINK-STATES.md):

- the hub holds its pull request as open, and the link's involvement rows tie it to a pull request the reader holds in a listed, coordinated repository, the tie `agent_hub.automerge.reads` decides by;
- no device reported its end: a link with an outcome shows no `waiting` and no `stopped`, also after its pull request was opened again;
- the auto-merge its row shows is `waiting` with a reason other than `not_tied`, `not_core`, `not_read_yet`, `workgroup_off` and `no_merge_account`, so the workgroup's switch is on and names a usable merge account.

The filter `auto=waiting` of the list holds exactly these links.
No decision about a merge reads the figure, and no condition changes.

## Addendum of 2026-12-31: the hub's own merge of the base keeps the exemption

The hub merges the base into a finished pull request that is behind in a file it changes ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The base is taken in", #4680).
No session publishes that commit, so no device names its boundaries, and a merge owner's pull request on a protected path would lose its exemption by the hub's own act.
So the hub keeps the row of `hub.core_head_write` a push of the owner's task that merged the base would have left (`agent_hub.automerge.takenin`).
Its task is the one of the head before, its one boundary is that head, its `base_sha` is the merged commit of the base, and its `operation_id` is the ID of the row of `hub.base_take`.

The row is written only if all of this holds:

- the hub sent a base merge for exactly the first parent, and that call proved no other head yet;
- the first parent has a row with boundaries of a merge owner's task;
- the commit has exactly two parents, and the second one is on the base;
- GitHub verified the signature of the commit;
- the author of the commit is the bot account of the platform's own App;
- the content of the commit is the automatic merge of its two parents and nothing else ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md), `review_carry.automatic`), also in the CSV lists that record otherwise takes by lines.

The last two keep somebody else's commit out: a merge with the same parents that a session pushed, or a conflict solved in GitHub's editor, is signed as well and can hold any content.
`hub.core_head_chain` judges the row like every other one: the first parent has to be proven itself, and an answer of GitHub has to name the second parent contained in the default branch.
So the proof itself is not weaker.

Whatever does not read leaves the head without proof, and the next build of the facts asks again.
GitHub's documentation does not say whom it names as the author of an `update-branch` commit of an App.
Where it names somebody else, the head stays without proof, waits with the reason it had before this addendum, and the owner's task's next push heals it.

## Addendum of 2026-12-31: a skipped run of a workflow the base deleted holds no head

DFXswiss/app#2688 and #2705 deleted six canceller workflows and their entries in `lifecycle.ignored_workflows`.
Branches from before still start them, and the only job of each is always skipped.
Such a run was no documented skip any more, so the finished heads of #2700, #2716 and #2720 stayed held with the reason `checks`.

The check suite of a workflow run is left out like one of an ignored workflow (addendum of 2026-12-15 "two reviews on the head", point 2) when all of this holds (`agent_hub.automerge.hubfacts._left_out`):

1. The run is completed and GitHub concluded it `skipped`.
2. Its workflow file is not in the tree of the base branch at the commit the branch points to now, the tip, and that read succeeded.
   Where the default branch is another branch than the base, the same holds at the tip of the default branch: a workflow it still has is not deleted.
3. The comparison of exactly that commit with the head does not name the path, also not as the old path of a rename, and is complete and in form.
   It is complete when it names as many files, added and deleted lines as GitHub counts for the pull request; the same function judges it for the build's own list of files (`hubfacts._file_facts`).
   GitHub's file list of the pull request does not say which commit of the base it was made against, so it proves nothing here.
   GitHub names at most 300 files in a comparison, so a pull request with 300 or more stays held.
4. The trusted lifecycle does not name the workflow as required, conditional (whether or not the condition holds for the pull request) or light, nor with required checks.
   It is read at the same tip, or, where the default branch is another branch than the base, at the tip of the default branch.
   It names no heavy workflow since [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md).
5. Every listed check run of the suite is completed and skipped, there is at least one, and each is proven to be a job of a workflow run of the suite (`hubfacts._jobs_alone`).
   GitHub adds a check run a workflow creates with its token to any suite of GitHub Actions on the commit ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)), so a failed, cancelled, running or skipped one of a workflow that still exists may stand in the suite of a skipped run.
   The proof is GitHub's list of the jobs of exactly that run and attempt: it names the ID of the check run with the address of a job, `https://github.com/{repo}/actions/runs/{run}/job/{id}`, and every entry of the list is a skipped job in that form.
   The list must be whole by GitHub's `total_count`, as in point 7: the hub reads its first 100 entries, so a run with more jobs stays a check.
   Where the suite has several workflow runs, the list of each one must read in that form, so a valid one never hides what another did not say.
   The ID alone proves nothing, since GitHub lists a check run written with a token among those jobs too, but with the address `https://github.com/{repo}/runs/{id}`.
   Read on 2026-12-31 at commit `00b6a912` of DFXswiss/agent, the trial of ADR-2111: 159388083975 is a job of run 51570587480, and 159388167555 a check run which that job wrote and GitHub lists under run 51566923268.
   The writer chooses the `details_url`, never this address (`html_url`): it is no parameter of the API, and in that trial it named the check run although a `details_url` was set.
6. Every other workflow run of the suite meets points 1 to 4 as well.
7. The lists of the check runs and of the workflow runs are complete: GitHub's `total_count` is a whole number, not negative, and names no more entries than it gave.
   A list that lacks one may lack a failed run of the suite.
8. At the end of the build the base, and the default branch where point 4 read it, still stand at the commits of points 2 to 4.
   GitHub's last answer of the pull request, asked again whatever the deliveries prove, still names the same base and the same default branch, since another one may require the workflow.

What is unknown or did not read counts as before, and so does every other conclusion of such a run: a failed or cancelled run of a deleted workflow still holds the head.
A base without any workflow file cannot be told from a commit GitHub does not serve yet, so its answer `404` leaves nothing out.
Right after a push that answer may also be wrong, so a first `404` of the listing or of the trusted configuration at a commit is not kept as final: like the one of the check definition (#4601) it counts as unread, GitHub is asked once more after 30 seconds, and only a second `404` stands.
A comparison that does not read, a `404` among them, or that fails point 3 by its count or form is not kept as final either (`hubfacts.UNFIT`).
The head stays held, is built again after 0, 4, 15 and 60 seconds and then at its ordinary rebuilds, and each of these builds asks for the comparison once more; its facts are not renewed without a build meanwhile.
A head whose merge base moved without a push to it, so that the comparison and GitHub's figures differ, stays held until they agree again.
A listing counts as read only when each entry names a file of its own by its bare name and by the path of exactly that name.
A path of the comparison, the listing or a run counts only in the one form GitHub writes it: relative, without an empty, `.` or `..` part, a backslash or a control character (`hubfacts._is_path`).
The path of a run may have a space in its file name, and only printable ASCII without `%` and `@`, since another way to write the name, or a ref beside it, would make a file of the listing look deleted.
An ID counts only as a whole number above zero and below 2^63 (`rules.checks.github_id`, the one rule for the facts, the rules of a merge, the heavy rows and the coordinator's re-run), so a check run and a workflow run never meet at a value that names no suite, and a workflow run without a known suite leaves nothing out.
A check suite that is there but out of form is never taken for an absent one (`hubfacts.ODD_SUITE`): only a check run GitHub names no suite of reaches the older exception for the cancellers' skipped job `nothing to run`, any other stays a check.
The mirror of the deliveries refuses a check run with such a suite instead of keeping it without one, so its commit stays unknown and GitHub is asked.
A run whose own ID does not read has no place in an order by ID, so it neither replaces another run of its name nor is replaced by one (`rules.checks.undisplaced`), and of workflow runs the same holds within one second (`rules.checks.latest`).
A workflow run whose `created_at` is missing, out of form or no real time, such as one of month 13, has no place in the order by time either.
Each such run is judged beside the newest one that has a place, and the worst result counts.
The light-check rule of every merge (`rules.light`, `rules.gate`) and the required checks of a release (`mergepolicy.inputs`) judge such a run in the same way.
In the gate of agent CI a check run that did not pass and has no ID also stands in front of the statuses, so no green status of its context hides it (`rules.gate.found_of`).
The coordinator re-runs nothing on a head where a workflow run names a check suite out of form, since it may be a second run of any suite.
A list of jobs that does not read or does not prove point 5 is asked again by each later build, like the comparison.
A skipped run in general stays no pass.

- **One set of suites:** `checks`, the state of the light checks alone, the running checks, the helper jobs, the ignored checks of the release page and the state of the checks in the triage of the coordinator leave out the same check suites.
  `red_checks` leaves out none, as before: it counts every listed check run, and a skipped one is not red there.
- **The workflow runs** are read for a head with a skipped check run also where the lifecycle names no workflow, so a repository may delete its last ignored entry together with the workflow.
- **The release page** leaves out a suite of an ignored workflow whatever it says, but of a deleted workflow only the check runs, and only while the hub's own row of the run says skipped too.
  That row is synchronized apart from the facts, and a failed check suite keeps its name on the page.
- **Reads:** the hub asks for the tip of the base and the listing of `.github/workflows` at that commit only for a head with a skipped run that may be left out, and for the comparison and the configuration only where the workflow is gone.
  All are read at the commit and not by the branch's name, whose answer may be up to 30 seconds old.
  At a commit they never change, so all pull requests of the base share one read of the listing and of the configuration per commit, one listing more per commit of a default branch that is not the base, and each head costs one comparison per commit, one more for each build while it proves nothing.
  The jobs of point 5 are read last, only where all else holds: one request per workflow run and attempt, kept once it proves them.
  The hub's own rows of the check runs hold no address, so the list of the jobs serves both ways to read a head.
  Such a build is remembered like any other, so a later due time renews its facts without a request while its inputs stand: the listing of the base stands on the base's proven tip, the one of another default branch on the proven tip of that branch.
  The hub keeps with each tip the branch it asked for (`hubfacts.Used.tips`), so a listing of one branch at the commit of the other proves nothing and the next due time builds again.
- **A base that moves during the build:** the end of a build that left such a run out reads the tips of point 8 again (`hubfacts._still`).
  Where one is another commit or does not read, or the default branch is another one, the build is dropped and the head is held until the next build, which judges the new commit.
  Nothing is judged a second time in the same build: a push can bring the workflow back, name it in the configuration or change what the pull request adds, and one comparison of the tips covers all three.
  The dropped build is tried again after 0, 4, 15 and 60 seconds (`told.AGAIN_S`), so a base that moves every few minutes holds no finished head for long.
- **A base that moves after the build:** the facts keep the base's tip of point 8 as `base_tip` in every repository, and the merge executor writes no merge while the hub knows another head of a listed base (`hubfacts.at_tip`).
  So a second push that brings the workflow back holds the merge until the next build also where the merge state was not current and the push made no facts due.
  Facts of a build that left no run out name no tip outside the repositories whose light checks the platform runs, and nothing is compared for them, as before.
  The tip of a default branch that is not the base is compared only during the build; after it the age of the facts ends them (`MAX_AGE_S`).
- **No push is needed:** the push that deletes the workflow makes the facts of the open pull requests of the base due at once where their merge state was current.
  Otherwise the facts of a finished pull request are due five minutes after their last build (`REBUILD_S`), and a remembered build never outlives a moved base.
- **The entries of a deleted workflow** in `ignored_workflows` may go with it, as long as its runs on older branches are skipped.

`tests/platform/hub/automerge/test_hubfacts_deleted_workflows.py` holds the three heads and each case that stays held.

## Addendum of 2026-12-31: a draft names what holds it

On 2026-12-31 eight finished pull requests showed only the reason `draft`, and all of them still owed the rows of the heavy runs.
The hub was right to hold them, but `draft` comes before most conditions, so nobody saw why.

A draft now shows the one thing that keeps the hub from marking it ready (`agent_hub.automerge.conditions.draft_reason`).
`draft` itself stays only while the hub knows of nothing that holds it, which is also so while it has no facts of a new head; so its next step says that the hub marks it ready once nothing else holds it.
Of several the first in this order is named, always the same; once it is gone the hub judges the remaining ones and names the next:

1. what no work on the head lifts: `fork`, `release_base`, `base_not_allowed`;
2. a person's hold: `draft_hold`;
3. a conflict with the base in the reader's row: `not_mergeable`, since no light check starts during a conflict;
4. the steps in the order they are done: `review1`, `review2` with a merge blocker, `checks`, `heavy_rows`, `review2` that is still missing;
5. what the pull request and GitHub's settings owe: `changes_requested`, `pr_text`, `summary_missing`, `protected_path`, `merge_method`;
6. a verdict on the rows of the heavy runs that the hub could not read or that nobody gave yet: `ready_unread`, since nobody knows of an open or red run; `heavy_rows` names only those.

A finished draft that none of these holds is marked ready by the hub, but not always.
Then it names why instead of `draft` (`agent_hub.automerge.store._not_marked`):

- `draft_hold`: a person's hold as the Ready rule of [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) reads it;
- `ready_writer_unavailable`: the hub has no writer for the organization now;
- `ready_stopped`: the three tries of the hub to mark this head ready ended without the write;
- `ready_unread`: the hub could not read whether a person holds the draft, or which approval policy applies, so its Ready rule refuses until it has read them.
  What could not be read names no person and no release base: anything else that holds the draft is shown first.

`heavy_rows`, `summary_missing`, `ready_writer_unavailable`, `ready_stopped` and `ready_unread` are new words for holds that had none; they are no condition of a merge.
What comes before `draft` in section 3 (`not_admin`, `not_eligible`, `waits_for`, `earlier_open`, `no_change_yet`) is shown as before.

- Only what is stored and shown changes: Ready, the start of the light checks, the notices to the task and the merge are still decided on the first missing condition.
- The hub names the reason without a device's report: after each decision of its own pass, and after a build of the facts that changed (`agent_hub.automerge.store.name_wait`).
  It writes nothing while the reason stays, marks no notice as told and orders nothing.
  An error at one link leaves the others named; that pull request, one whose row is locked and one beyond the links read at once are named by a later sweep.
  That holds after a build as well as in a sweep, and after twelve errors at a link (`hubdecide.NAME_TRIES`) the pull request waits for its next change.
- A shown reason never changes a decision.
  The list of what waits for a person reads the stored reason as well (`agent_hub.attention.pulls`): `refused`, `stopped` and the reasons why the hub cannot hand a merge over (`conditions.HAND_OVER`) say there that a person merges, and `approvals`, `named_checks` and `quiet_time` say what the link waits for.
  It shows, and decides no merge.
  The one decision that rests on a stored reason is an order taken back (`outdated`): during a merge freeze such a link is left alone (`agent_hub.automerge.store._rests`), and the hub names nothing there either.
  Outside a freeze the hub names what is missing now, and `outdated`, or why it cannot hand the merge over, when nothing is; the mark `outdated` in `noted` then keeps what the last decision left (`_taken_back`).
  Its place names the reason it was written with, so a mark that a rolled-back hub left beside another reason of its own says nothing (`_marked`).
- After the commit of a changed reason the hub wakes the job `contexts.link_states`, whose rows the lists show (`linkstates.wake_to_tell`).
  The job sends one frame `pulls` per organization once these rows are stored, so an open page reads the new reason and never the old row again.
  While the rows of a workgroup cannot be stored, its frame waits for the first pass that stores them; the passes keep their interval, and no frame goes out meanwhile.
  What is asked of the pass is memory of the process, so the stored row is the lasting mark: a pass that stores another state or reason than the row showed sends the frame also when nobody asked it, such as after a restart.
  A pass that changes no reason and was asked by nobody sends none.
  A device's report that changes a reason wakes the job the same way, also when the head had the reason before.
  That comparison is only a safety net ([KONZEPT E-105](../KONZEPT.md#e-105)): when a pass stores reasons of decisions and no wake names their workgroup within 60 seconds after that pass, the hub logs this finding once (`metric pr_link_states_reason_lost`, with the workgroup and the number of links).
  Each finding has its own 60 seconds: a wake lifts only those whose time is not over, and one whose time is over stays until the next run of the job that reaches the database logs it.
  At most 1000 findings wait (`linkstates.UNANNOUNCED_MAX`); beyond that the oldest are logged at once.
  A wake names a workgroup and no decision, so a loss in a workgroup that another change announces in that time is not logged, nor is a finding of a process that ends before it logged it; the pages are told in both cases.
  A reason that changes without a decision, such as by a new head or the switch, is no loss (`agent_hub.contexts.linkstates`, "What the event path lost").
- The hub's own pass writes one audit row per head and reason, also when the reason comes back or the hub restarts: the row of the link keeps the reasons named so far (`noted`), so no decision reads the audit ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 6).
  A device's report writes another row for a reason the head named before when it follows a refused or outdated attempt or a failed read of the head (`_repeats`): the audit then shows that the wait began again.
  A reason without facts of the head is audited whenever it or its detail changed, as before.
  A wait for the workgroup's constraints (`constraints_unjudged`) counts with its cause: the hub's own pass stores the cause and its repair as a report does, and another cause has a row of its own.
- The page and the agent tool add what comes next and who does it: the hub, the task or a person.
  A refused attempt says that the hub tries again when the pull request changes, a stopped link that a person sets auto-merge again or a new head comes.

Data: hub migration `20261231064218_auto_merge_draft_holds` adds the five reasons and the column `noted`; no row changes.

## Addendum of 2026-12-31: a creation counts only for the pull request it created

The hub keeps one pull request per repository name and number (`hub.core_pull`), and a device named a created pull request only by name and number.
After a repository was replaced under the same name, a creation of the old pull request could count for the new pull request of the same number.
This happened when the creation was registered before the replacement, or registered late after it, for example after an outage.
The new pull request then counted as created by the old task, and the exemption of the addenda of 2026-12-26 and 2026-12-28 took its branch for created pull requests instead of asking for the real author; `HEAD_OWN` still kept foreign code out.

- The device names GitHub's ID of the pull request with the row of a creation or adoption (`pull.id`, contracts/changes/CREATION-PULL-ID.md), and the hub keeps it with the row (`hub.core_pull_task.pull_id`).
  Any other role that names it is refused at `/pull/id`.
- The comparison only ever takes an exemption away, never gives one: a row of anybody else counts against the exemption whatever pull request it names, and a creation counts for it only when it is proven to be the creation of the present pull request.
  So `admins.CORE` asks that every creation names an admin's task and at least one is proven; `owners` keeps every writing row as a write of its task and asks the proof only of the creation that takes the branch for created pull requests.
  A pull request whose creation is not proven goes the way of a pull request without a creation (the author's confirmed account), and every task that wrote to it, a creating one too, must still be the merge owner's.
- Each decision compares the creation again (`agent_hub.automerge.admins.creation_counts`).
  The mirror's row of the number (`hub.gh_pull` under the repository's present GitHub ID) is compared only when GitHub's creation time in it is the reader's (`hub.core_pull.created_at`); the login takes no part in finding it, so a row of another login still shows that the IDs differ.
  After a replacement a delivery moves the reader's row at once, but `hub.core_repo.github_id` changes only at the next successful read of the repository, so until then the mirror's row under the old GitHub ID is the old pull request and is not compared.
  The mirror holds only what the projection of the stored deliveries writes (`agent_hub.ghmirror.projector`); a read of the repository writes no mirror row, so a pull request whose delivery the hub never stored has none, however often it is read.
  If the creation's ID is the ID of that mirror's row and the row names the reader's author (`hub.core_pull.author`, compared without case), the creation is proven; if the two IDs differ, it never is, whatever login the row names, and neither is it for the same ID of another login.
- **Without an ID to compare** (a row of an older device or from before this addendum, or no mirror's row of the reader's creation time yet) the hub decides by what it proves itself; a known ID beside a found mirror's row never comes here.
  The creation is proven only if the hub received the end of its operation (`hub.core_pull_task.at`, which is `hub.operation.finished_at`, the hub's receive time) no earlier than 60 seconds (`CREATION_SKEW`, for the clocks) before GitHub created the present pull request of the number (`hub.core_pull.created_at`), since no operation creates a pull request that does not exist yet.
  It is not proven either when the mirror holds a pull request of the creation's ID that GitHub created at another time or with another or missing login.
  Without the reader's row of the pull request it is not proven: in doubt it is nobody's.
- **The author's account** of a pull request without a proven creation (`agent_hub.automerge.owners`, way (b)) is read from the same mirror's row, and only when GitHub's creation time in it is the reader's and its login is the reader's author (`hub.core_pull.author`), compared without case, an App's login with its `[bot]` suffix on both sides (follow-up of #4731 and #4777).
  Until the next read of a replaced repository the mirror's row of the number is the old pull request, whose author says nothing about the new one; after that read the row of the present pull request exists only once a delivery of it was projected.
  In both cases the author is unknown and gives no exemption.
- Nothing is decided for good: a rightful creation that the hub cannot compare yet counts once the reader's row or the mirror arrives, and the ID stays with the row, so a replacement inherits nothing by it, apart from the gaps below.
- What is left open are two gaps, each no worse than before this addendum, when every such row and the author of the mirror's row of the number counted.
- **A creation decided by the times alone** - without an ID, or with one the mirror never held - is proven for a replacement whose pull request GitHub created before the hub received the end, plus 60 seconds.
  `at` is the time the hub received the end of the operation, not the time the operation ended, so the gap lasts as long as the report is delayed.
  For example, an older device creates r#1 and goes offline before it reports the end; the repository is replaced and somebody else opens the new r#1; the report arrives two hours later, its `at` is later than the new `created_at`, and the creation counts.
- **Two pull requests of the same number created in the same second**: GitHub's creation time has whole seconds, so when the old repository and its replacement opened the number in the same second, the old mirror's row passes the comparison of the times while `hub.core_repo.github_id` is stale.
  Since the follow-up of #4731 and #4777 the old mirror's row counts, for the author and for the creation's ID alike, only where its login is the reader's author (`hub.core_pull.author`), so a pull request somebody else opened in that second is no longer part of the gap, and the author half of it is closed.
  What is left is the same account opening both pull requests in that second: then the old pull request's ID proves the old creation for the new pull request.
  The next successful read of the repository, which moves its GitHub ID, ends only that proof by the ID.
  Until a delivery of the new pull request is projected, the mirror then holds no row of the number under the new GitHub ID, so the times decide; they fit, and the old creation by the same account still counts for the new pull request.
  The gap ends only once that delivery is projected, when the mirror's row of the new pull request contradicts the old ID.
  The reader's row kept no ID that could be compared when this was written; since migration `20270101234500_merge_release_identity` it does, and the addendum of 2027-01-02 compares it.
- A creation of somebody else is never part of either gap: it always counts against the exemption, and so does every writing row of anybody else.
  Where a creation of the merge owner's task takes the branch for created pull requests, the merge owner's exemption (`owners.CORE`) still asks that a recorded push of a merge owner's task published the present head (`HEAD_OWN`); `admins.CORE` and the created branch of `owners.ADMIN_OR_OWNER` do not ask it.

Data: hub migration `20261231054500_core_pull_task_pull_id` adds the nullable column with its check; no row changes.
Roll-out: an older hub refuses `pull.id` at `/pull`, and a newer device sends the row once more without it (`agent_runner.contexts.prlinks.send`); a row of an older device carries none and is decided by the times.
There is no new feature switch; the owner asked for none.

## Addendum of 2027-01-02: a creation is compared with the ID the reader keeps

- **The comparison**: `admins.creation_counts` first compares the creation's ID (`hub.core_pull_task.pull_id`) with GitHub's ID of the present pull request (`hub.core_pull.github_id`), which every delivery and every read writes together with the rest of that row.
  Where the two differ, the creation is never proven, whatever the mirror and the times say.
  So neither the repository's stale GitHub ID nor a mirror that does not hold the present pull request yet counts an old creation for it, also where the same account opened both in the same second or the hub received the end late.
- **It only takes a proof away**: where the IDs are equal, or one of them is missing, the rules of the addendum of 2026-12-31 decide as before.
  An equal ID alone is not enough: a hub of the version before the column writes a replacement over the row and leaves the old pull request's ID in it.
- **One gap stays**, with the two cases named there, only where the two IDs cannot tell the pull requests apart: the creation has none, the reader's row has none, or the row still has the old pull request's because a hub of the version before the column wrote the replacement over it.
  In the last case the creation of the replacement, which names its own ID, is not proven either.
  A newer device names the ID with every creation, and the next delivery or read of a pull request by this version gives its row the present one; only a creation stored without an ID stays so.
- **The author's account** (`owners.AUTHOR`) needs no such comparison: it asks for the same creation time and login, and an old pull request by the same login names the same account.
- **Two reads that began at the same time** (`agent_hub.pulls.store`), or in processes whose clocks differ, stay without an order; of their two writes the later one stands.
  This is accepted for these reasons:
  - the ID, the creation time and the author of a row this version writes come from the same answer or delivery of GitHub, so the creation proof compares no parts of two pull requests, apart from the row of an older hub named above;
  - a listed branch's head has its own order by the number of its moves, not by a time;
  - the next delivery of a pull request writes its row anew, and the next reconciliation reads each one again that GitHub lists as open and whose time, head, checks, number of comments or answered merge state differ from the row, and each one the hub alone holds open;
    it compares neither the ID, the author nor the creation time, and no pull request that is closed on both sides, which nothing merges any more;
  - a merge names the exact head it was decided for, so GitHub refuses it when the branch has another one.
  A number per read would need a counter for every repository and pull request that each read and delivery has to lock, for a difference that the next delivery or read removes.

Data: no migration and no changed row.

## Consequences

- People no longer merge into `develop`; they watch the release pull requests and merge `develop` → `staging` →
  `main`.
- The guard's rules become the gate of every change that reaches `develop`; a gap in them now merges code. §4 keeps the
  gate itself out of reach of auto-merge.
- More merges in less time move `develop` faster; [ADR-497](497-a-moved-target-branch-is-never-a-reason-to-wait.md)
  stays, and conflicts show as today.

## Alternatives considered

- **GitHub's own auto-merge** (`enablePullRequestAutoMerge`): it needs required checks in branch protection, which the
  Free plan lacks for private repositories (spec 16, D-9), cannot express the A38 review rules, and anyone with write
  access switches it on, also the author's agent.
  Rejected.
- **A label `auto-merge`**: anyone with triage rights sets it.
  Rejected as the setting; it may be shown as a mirror.
- **The working mode `merge_lane`** (ADR-098): a train with renumbering and one gate run; heavier and not built.
  Auto-merge may later hand its candidates to a lane instead of merging them one by one.

## Deviation from DESIGN.md

Yes: DESIGN.md refuses what this ADR proposes for pull requests with auto-merge into an allowed base: §2 ("Merge | The
client never merges.
A human merges."), §16 (`task close-from-pr … # verified human merge`), §19 ("this client
delegates merge to no one"), §19.1 ("Merge | Human | Never a client command"), §19.5 ("The terminal `merged` state
records a verified human merge"), §19.6 ("A human merges; claim completion only after that merge is verified."), §19.7
step 7 ("The human reviews and merges on GitHub"), §20 ("Autonomous merge | Already forbidden.
Stays forbidden."),
and for the pull request of the error-fix skill §21.1 ("Merge | A human"), §21.5 step 5 ("A human merges.
`pr.merged`
knocks as today.") and §21.6 ("A second hub state machine, leases, or autonomous merge" are not in that revision),
and §25.18 ("Autonomous merge.
A human merges.").
A person still merges the release pull requests and every pull request of §4.

As for the earlier deviations of the platform ([ADR-001](001-platform-packages-and-coexistence.md),
[ADR-002](002-hub-as-coordinator.md)), DESIGN.md stays unchanged on `develop`: the deviation is recorded in this ADR
and, once the owner accepts it with decisions D5 and D6, as a row of the table in `docs/platform/PLATFORM-DESIGN.md`
§5 ("§2 Merge, §16, §19, §19.1, §19.5, §19.6, §19.7, §20 Autonomous merge, §21.1, §21.5, §21.6, §25.18 | ADR-695").
The
owner accepted it on 2026-12-11 (§9); the row is in `docs/platform/PLATFORM-DESIGN.md` §5, and the rules of §8 point 4
now name auto-merge.
