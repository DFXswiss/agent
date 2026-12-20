# ADR-1822: An authorized agent tells the hub to merge now, and the answer names every blocker

Status: Proposed (2026-12-19, on the owner's order of the same day).
Builds on [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) (merge requests, grants, one executor) and [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (sessions never merge).
The hosted orchestrator acts for its user as [ADR-1528](1528-the-hosted-orchestrator-may-do-what-its-user-may.md) and [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) say.
It weakens no condition of ADR-1660 sections 4 and 5, [ADR-1658](1658-one-merge-assessment-of-the-hub-compared-in-shadow.md), [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md) or [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md).

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: `agent-platform pr merge <owner>/<name>#<n>` (and `--all --repo <owner>/<name>`) asks the hub to merge now, in one step, and answers the merge commit or one line per blocker; a refused merge request keeps every failing rule, and the hosted orchestrator's rules name the command.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner told the hosted orchestrator "merge alle pr die merge ready sind, beginne mit dem agent repo".
The orchestrator could not do it: its rules list merges among the operations refused to it, and nothing in them named the hub's merge requests of ADR-1660.
The owner, 2026-12-19, verbatim:

> dann muss das jetzt behoben werden, ein agent mit entsprechender berechtigung muss dem hub sagen können er soll mergen und der hub muss es dann auch machen

What existed: the route `POST /v1/workgroups/{wg}/merge-requests`, the grants, the executor and the commands `merge target` and `merge request` (ADR-1660), which need the workgroup, the base and the full head typed by hand and answer a queued request.
A refused request named only its first reason.

## Decision

### 1. `pr merge`: one step from the order to the answer

- `agent-platform pr merge <pull> [--wg <wg>] [--wait <s>]` reads the pull request as the hub keeps it (ADR-1137) and takes its workgroup from `--wg` or from the task the hub links to it.
  It asks the hub for exactly its head into exactly its base (the route of ADR-1660 section 2, no second door) and follows the request until it ended or `--wait` seconds passed (default 600, at most 3600, 0: do not wait).
  It answers `outcome` `merged` with `merge_sha`, `blocked` with `blockers`, or `pending` (still queued when `--wait` ended), plus `lines`: one line per blocker.
  It answers `unclear` when the hub did not answer as expected: a request may exist and still merge, checked with `merge list` or `merge show --follow`.
  A request that ended `cancelled` (by its requester or an admin) or `failed` (the hub could not complete the write after its attempts) is answered with that outcome and the hub's reason as its line.
- `pr merge --all --repo <owner>/<name>` does the same for every open pull request of the repository the hub keeps.
  It reports `merged`, `blocked`, `pending` and `unclear` (a request may exist; check with `merge list`) per pull request, and the `cancelled` and `failed` ones under `ended`.
- A `duplicate` (a live request of the organization holds the pull request) is followed when the workgroup's list shows it live.
  Otherwise it ended meanwhile or another workgroup holds it, and the outcome is `unclear`; an ended request of the list may be an old one and is never taken as the answer.
- The hub's rows are read in the form `merge target` reads them; a row out of form is `response_invalid`.
- A pull request into `staging` or `main` is never asked (`release_pull`); a release stays `merge request --release` under a release grant.
- A failure of one pull request is that pull request's line; the others go on.
  A task that cannot be read is `blocked` (`task_unreadable`, nothing was asked).
  A request the hub did not answer as expected may have reached it: the tool follows the pull request's live request from the workgroup's list, and without one answers `unclear` with the error's code and how to check (`merge list`, `merge show --follow`), never `blocked`; a request the follow could not read again stays `pending` with its ID.
- The tool's sentences of the codes the hub explains as well are the hub's, word for word (`prmerge.LOCAL_TEXTS`, kept equal by `tests/platform/test_merge_blocker_texts.py`, since the tool cannot import the hub).
  A draft and an ended pull request are reported from the hub's row without a request.
- A live request of the same pull request (`duplicate`) is followed instead of asked again.
- The tool decides nothing and never calls GitHub: every line is the hub's row, the hub's refusal or the hub's kept blockers.

### 2. Authorization stays the hub's

- The hub checks the caller as ADR-1660 section 2 says: write rights in the workgroup, a merge grant of the repository and base (set by a merge manager), the organization not frozen, never a session (`mode_needs_instruction`).
  The hosted orchestrator asks for its user (ADR-1528); its requests are audited as made by its agent (`pr.merge_request`).
- A refusal is a blocker line (`no_grant`, `forbidden`, `mode_needs_instruction`, `frozen`); nothing is queued.

### 3. A refused request keeps every blocker

- `hub.merge_request.blockers` (migration `20261219171500_merge_request_blockers`): the codes of every rule that blocked the head, in the order of the assessment, at most 20, exactly on a refused request.
- The assessor names them in `Assessment.blockers` (`agent_hub.mergepolicy.engine.HubAssessor`): a refusal of the workgroup's constraints first, then every rule of the assessment that fails or did not read.
  `reasons`, and with it the request's `reason`, stay as ADR-1660 section 4 says, so auto-merge reads what it read before.
- A check before the assessment (`stale_head`, `grant_revoked`, ...) and a refusal of GitHub keep that one reason as the blocker.
- The routes answer `blockers` as `[{code, text}]`, one sentence per code (`agent_hub.merging.requests.blocker_lines`), additive to the request's form.
- Every statement that reads a request (`requests.COLUMNS`: the list, the request, its cancel) now reads the column `blockers` as well, and the executor's end of a request (`executor.END_SETS`) writes it; no statement is added, each keeps its plan by its key or index, and the sentences come from one map built when the module loads (`requests.BLOCKER_TEXTS`).
  `tests/platform/hub/merging/test_merging_timing.py` measures every route of merge requests on a volume whose 1,901 refused requests of the measured workgroup each keep the most blockers (20), and the executor's refusal with 20 blockers; every call stays below 100 ms (ADR-1191; figures in the pull request).

### 4. The hosted orchestrator's rules name it

- `images/harness/RULES.md`, "Hosted orchestrator" point 4: on its user's order to merge, the orchestrator runs `pr merge` (or `--all --repo`) and passes on the answer; its own merge operation (`github.merge`) stays refused.
- The guide (`src/agent_platform/guide.md`) shows both forms.

## Consequences

- "Merge every ready pull request of the agent repository" is one command of the orchestrator, and its answer names what merged and what blocks each other one.
- Nothing merges that ADR-1660 would not merge: the executor decides at the current head, right before its single write.
- Until a merge manager grants the person merges of a repository and base, `pr merge` answers `no_grant`; that grant is a person's decision.
- The web client still shows the request's state and reason; showing `blockers` there is a later step of the web client.

## Alternatives considered

- **A new hub route "merge now"**: a second door beside the merge requests, which ADR-1660 section 3 excludes.
- **Lifting the orchestrator's refusal of `github.merge`**: a session merging, which ADR-1433 excludes.
- **Computing blockers in the tool**: the tool decides nothing (E-58); only the hub's assessment knows them.

## Amendment (2026-12-20): preflight, remediation and a verified completion

### Context

On 2026-12-20 a person's coordinator ran `pr merge DFXswiss/app#2315 --wg <wg>` on the person's explicit order to merge.
The pull request was ready: green light checks and two clean A38 reviews of its head.
The hub answered `no_grant`, the workgroup listed no grant, and `can_manage` was false, so nobody in reach could set one; a person merged by hand.
The hub did what ADR-1660 section 1 says: nothing grants a merge but a merge grant a merge manager set.
What failed was the integration: the answer named the missing right only after a request, said nothing about who provides it or how, and never confirmed a merge against the hub's own record.

### Decision

- **Preflight**: before it asks, `pr merge` reads the workgroup's merge grants and its kept merge constraints from the hub, once per workgroup (`agent_platform.prmerge.Preflight`).
  No open grant of the caller, the repository and the base is `no_grant`, the hub's own check of the same rows (`grants.COVERING`).
  No current, undisputed kept constraints is `merge_criteria`, which the hub's assessment refuses for every head (`constraints.KeptCriteria`).
  Either is answered at once as `blocked`, and nothing is asked.
- **Remediation**: each such blocker comes with `remediation`: what is missing, the organization's live merge managers, the caller's `can_manage`, and the exact supported command per step, one line each (`  > <who>: <command>`).
  A missing grant names `merge grant-set --wg <wg> --person <caller> --repo <repo> --base <base>` for a merge manager, and first `merge manager-set --org <org> --person <user_id>` for an admin when the organization has no live manager.
  Missing constraints name a save of the workgroup settings (`wg settings`), which publishes them.
  A refused `no_grant` of the hub gets the same remediation.
- **The hub stays the authority**: a preflight read that fails (an older hub, a refusal) decides nothing, and the hub is asked as before.
  The preflight never grants, never sets anything, never infers a right from readiness or from the text of an order, and never reads GitHub.
- **Check only**: `pr merge --check` runs the row's checks and the preflight and asks nothing: `ready_to_ask` or `blocked` with every blocker and its remediation.
- **Completion**: a `merged` answer is confirmed against the hub's own synchronized row of the pull request ([E-93](../KONZEPT.md#e-93)): `verified` true only once that row is merged at exactly the head the request pinned; until then the answer stays `merged` with `verified` false and one line that says how to confirm it.
  A row merged at another head is `verification` `head_mismatch` and is never confirmed.

### Three paths, kept apart

- **Authorization** is a merge grant of person, repository and base (ADR-1660 section 1); it is provisioned by a merge manager and appointed by an admin, never by a session, an order's text or a pull request's state.
- **An on-demand merge** is a person's merge request under such a grant (`pr merge`, `merge request`), which the executor revalidates and writes once at the pinned head (ADR-1660 sections 2 and 4).
- **Qualifying auto-merge** is the hub's own path (ADR-695, ADR-1276): no grant, only a head in a class, entering the same queue with `actor_kind` `hub`.

### Consequences

- A person without the right learns it before anything is queued, with the person and the command that provide it.
- Nothing merges that ADR-1660 would not merge; no condition, grant or route changes, and the hub is not changed.
- The hub calls stay those of ADR-1660 and ADR-1316 D-7 (`GET .../merge-grants`, `GET .../merge-managers`, `GET .../merge-constraints`, `GET .../pulls/...`), each measured under ADR-1191 in their own suites.
