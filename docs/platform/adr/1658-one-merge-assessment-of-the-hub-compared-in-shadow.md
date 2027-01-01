# ADR-1658: One merge assessment of the hub, compared in shadow with the decisions of today

Status: Accepted (2026-12-18, under the owner's mandate of the hub-only merge); it changes no merge, and its enforcement is a later decision of the owner (section 8).
Builds on [ADR-695](695-auto-merge-per-task-and-pull-request.md), [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md), [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) and [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md).
It also builds on [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) and [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md), and it weakens no condition of any of them.
Amended on 2026-12-18 by the owner's decision that no GitHub role, ACL, ruleset or setting changes for hub-only merges ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): people keep their GitHub roles, so the Triage of the mandate and the Triage migration named below are not carried out.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md), for decisions 3 and 4: the assessment decides the hub's merges alone.
A rule that fails there holds no merge a person makes through their own GitHub account; the page shows it to them as a condition to name, for a release as well.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: The hub gets one canonical assessment of a pull request head for every repository and stage of the mandate, in one contract (`merge-assessment/v1`), built on the existing evaluation of auto-merge, the approval policy and the trusted configuration of each repository.
  A shadow comparison sets it beside the decision of today on the same facts, and a golden corpus of every repository and stage proves zero unexplained differences.
  Nothing is enforced and no hub path calls it yet.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's mandate of 2026-12-18, in short: the hub alone coordinates and carries out every normal merge of the core repositories, releases included.
A person acts through the Agent with scoped internal authority, or an explicit policy lets the hub merge unattended.
People on GitHub keep only Triage, except a few named administrators for outages.
Every safety property of the A38 guard and every stricter release and security rule stays, repositories without staging and a repository whose changes go to `main` without CI are respected.

Before the hub may enforce one decision for all of them, that decision has to exist in one form, and it has to be shown that it says nothing the decisions of today do not.
Today four things decide, each in its own place:

- auto-merge's conditions on the hub's facts (`agent_hub.automerge.conditions`, ADR-695, ADR-1316 P5);
- the A38 guard of each repository, a workflow pinned at a revision of this repository;
- the approval gate (`agent/approval`, ADR-871), only where the policy removed the guard;
- the rules a person follows for a release (CONTRIBUTING.md, "Release flow").

### Inventory of 2026-12-18

The default branches of the eight repositories of the mandate, read on 2026-12-18:

| Repository | Path | Guard | Guard pin | Required CI |
|---|---|---|---|---|
| agent | develop, staging, main | approval gate | none | `platform-pr-check` |
| app | develop, staging, main | workflow | `4893350b` | `pr.yml` |
| front-api | develop, staging, main | workflow | `3528240c` | `test.yml` |
| wallet-api | develop, staging, main | workflow | `4893350b` | `wallet-api-ci.yml` |
| packages | develop, main | workflow | `4893350b` | `pr.yaml` |
| docs | develop, main | workflow | `0cfe1158` | none declared |
| private API repository | develop, staging, main | workflow, own App | `36c802dd` | two workflows |
| private notes repository | main only | none | none | none |

The differences that matter for one decision:

- The guards run four revisions, and every one is older than the hub's copy of the guard (`agent_hub.automerge.rules.guard`, which follows `develop`).
- Counted as commits of `develop` after the pin that change `src/agent_cli/a38_guard.py`, `a38_review.py`, `pr_guard_config.py`, `readme_only.py` or `.github/actions/a38-guard/`: `3528240c` (2026-11-16) lacks 14 and `36c802dd` (2026-11-17) 12.
- `4893350b` (2026-12-11) lacks four by the same count: the approval gate judging A38 (#932), auto-merge (#936), the reduced review of merge-only heads (#1193) and the visual baseline carry (#1525).
- `0cfe1158` is a release merge of `main` (2026-12-12) that `develop` does not contain.
- So the guard's commit status and the hub's own count of the reviews of a head can disagree; the assessment shows such a head (`guard_divergence`) and decides on both, as auto-merge does.
- One repository's guard uses an App of its own; the others use the workflow's token, and agent has no guard at all (ADR-871 phase 3).
- `public_ci_on_github` is set in agent, app, wallet-api and packages, not in front-api and docs.
- docs declares no lifecycle, so no required workflow: a feature head there passes `checks` only when every check that ran passed and at least one ran (auto-merge's rule, unchanged).
- A release gate for `main` exists in agent (`platform-release-gate.yml`), app and wallet-api (`release-gate-main.yml`), not in front-api and the private API repository.
- The approval policy admits only `staging` as the head of `main` (`bases.main.heads`), while packages and docs release `develop` into `main` (`policy_path_conflict`).
- The approval policy names `merge: agent` for `staging`, while CONTRIBUTING.md lets only a person merge a release pull request (`policy_merge_agent`).
- The private notes repository's rules send every change to `main` itself, without a branch or pull request; the mandate allows no direct write any more.

## Decision

### 1. One assessment in one contract

- `agent_hub.mergepolicy.assess.assess` assesses one head and gives an `Assessment` in the words of `merge-assessment/v1` (`agent_hub.mergepolicy.contract`, `contracts/changes/ADR-1658.md`).
- The assessment names the profile, the stage, every rule of the stage with its outcome, source, record and explanation, the first failing rule, the verdict, the authorization, the executor and the hub's wishes to mark a draft ready and to start the light checks.
- The executor is always the hub; a person never executes a merge in this contract, a person authorizes one.
- The assessment is pure: it reads nothing and writes nothing, so the same inputs give the same assessment to the byte (a replay, a repeated report, a rollback of the switch of section 8).

### 2. The profile follows from the trusted state, never from a name

- `agent_hub.mergepolicy.profile` derives the profile from the normalized `.github/pr-guard.json` of the default branch, the default branch and the approval policy.
- `three_stage`: `a38.exclude` names `staging` and `main`; `two_stage`: it names `main` only; `main_direct`: no file and the default branch `main`; everything else is `undeclared` and fails closed.
- The stage of a pull request is `feature`, `release_staging`, `release_main`, `main_direct` or `unknown`; a release pair from a fork and every pair off the path is `unknown`.
- A pair off the path is `blocked`; a trusted configuration that did not read is a fact that did not read, so its rule `stage` is `unknown` and the head waits.

### 3. The rules are the existing ones

- On the stage `feature` the rules are auto-merge's conditions, with the same predicates (`agent_hub.automerge.conditions.CHECKS`), so the assessment of a feature head cannot drift from auto-merge.
- `not_eligible` becomes the authorization: a class of ADR-1276 or a merge order of ADR-1433 is `unattended`, everything else `person_order`.
- A fact the hub did not report is `unknown`, never `pass`; the verdict is `merge` only when every rule passes and the authorization is `unattended`.

### 4. A release is assessed and stays a person's order

- `release_staging` and `release_main` check the pull request's state, the policy's heads of the base (`release_head`), the policy's reviews of the base, every check that ran on the head and on GitHub's merge commit and every check the trusted lifecycle requires (`checks`), migrations, mergeability, change requests and the merge method.
- The authorization of a release is always `person_order`: the release rules of today let only a person merge a release pull request, and the mandate keeps that stricter rule.
- Under the mandate the person orders it through the Agent and the hub carries it out; the production release keeps the one valid approval of ADR-758 on top.

### 5. A repository without staging, CI or guard

- `main_direct` checks the pull request's state, `checks_without_ci` (nothing ran passes, a check that ran must pass), mergeability, change requests, the text and the merge method; its authorization is always `person_order`.

### 6. The shadow comparison

- `agent_hub.mergepolicy.shadow.legacy_of` gives auto-merge's decision on the same facts, with the workgroup's switch and merge account given, which decide whether the hub acts, never what a head is.
- `compare` gives `agree`, `explained` or `unexplained`.
- On `feature` agreement is exact: the legacy reason is `not_eligible` exactly for `person_order`, else the first failing rule, and both wishes are equal.
  While the changed files of the head are not known, the legacy reason of `protected_path` and `rules_mixed` is `files_unread` ([ADR-4767](4767-rules-documents-change-alone-and-with-an-admins-release.md)), the same hold by its true name.
- `explained` covers only differences in which the assessment is the stricter or the same in effect: `release_flow` (decision 4), `main_direct_profile` (decision 5), `stage_outside_path` and `config_unreadable` (decision 2).
- A case in which one side would merge and the other not is never explained.

### 7. The golden differential corpus

- `tests/platform/hub/mergepolicy/corpus.py` builds the cases of every repository and every stage of its profile: success, a person's order, a merge order, review and check failures, forks, protected paths, conflicts, a merge queue, held drafts, a guard that disagrees with the hub's count, releases, off-path pairs, stale facts, outages and an unreadable configuration.
- The private repositories are stand-ins `example/...` of the same shape (CONTRIBUTING.md names no private repository).
- The golden files hold the assessment in short, the legacy decision and the comparison of each case; `tests/platform/hub/mergepolicy/test_golden.py` fails on any change of a case and on any `unexplained` comparison.
- On 2026-12-18 the corpus has 253 cases: 158 agree, 95 explained (53 `release_flow`, 32 `stage_outside_path`, 5 `main_direct_profile`, 5 `config_unreadable`), 0 unexplained.

### 8. Safe defaults and the way to enforcement

- No hub path calls the assessment in this change: it changes no merge, no route, no table and no runner.
- The next steps, each a pull request of its own: the hub records the assessment and its comparison of every built head beside its facts (behind a switch that stays off on staging and production), then the Agent shows them (the hub's routes, within 100 ms per ADR-1191), then the executor of the mandate takes the verdict.
- The assessment is enforced only after the owner's decision, on zero unexplained comparisons over the golden corpus and over the shadow records of production, and after the hub holds its own write credential (ADR-1316 P6, decision D-1).

### 9. What this supersedes and what stays compatible

- Nothing is superseded while the assessment runs in shadow; every record named above keeps its force.
- On enforcement the assessment's verdict replaces auto-merge's decision as the hub's decision; auto-merge's conditions stay its rules on the stage `feature`, so every refusal code of ADR-695, ADR-1153 and ADR-1276 keeps its meaning.
- On enforcement "a person merges" of ADR-1433 section 3 and of CONTRIBUTING.md ("Release flow") reads "a person orders the merge through the Agent and the hub carries it out"; the release review, the Cloudflare security review, the heavy suites of the release gate and the production approval of ADR-758 stay.
- The guard workflows and the approval gate stay until the assessment is enforced; their removal is a later change of each repository (the Triage migration of the mandate).

## Open decisions

- D-1: the private notes repository's rule to write to `main` itself conflicts with the mandate; until the owner decides, its pull requests are assessed `main_direct` and need a person's order.
- D-2: the approval policy's `bases.main.heads` admits no `develop` -> `main` release of a `two_stage` repository; until the policy names it, such a release is `blocked` with `release_head` and the observation `policy_path_conflict`.
- D-3: the approval policy's `merge: agent` of `staging` against CONTRIBUTING.md's person for every release; the assessment keeps the person's order.
- D-4: the guards pinned at older revisions are either moved to one revision or removed with the approval gate in their place (ADR-871 phase 3); until then `guard_divergence` shows each head on which they disagree with the hub's count.
- D-5: the hub's facts carry no model of Review 2, so the policy's `review2_model` (ADR-1153) is checked by `github.merge` and the merge attempt only, not by the assessment.
- D-6: the hub's facts do not carry the status contexts a base's ruleset requires, such as `release gate` of `main`; a release whose gate has not posted yet can be assessed `person`, so until the facts carry them the release gate is enforced by the ruleset of `main` and the person who orders the merge.
  Closed by [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md): the facts carry the state of the declared release gate of the base (since 2026-12-28 the one the setting names, ADR-1153) and of every check its rulesets require, and the release stages hold until it passed (rule `release_gate`).

## Consequences

- One contract for the executor, the orchestration and the Agent's views of the mandate, available before any of them is built.
- Every difference between the new decision and today's is visible, named and recorded before anything is enforced.
- The inventory of guard revisions and configuration differences is kept as golden fixtures, so a change of a repository's trusted configuration shows as a changed case.

## Alternatives considered

- **A second rule set beside auto-merge**: two evaluations of the same facts would drift; the assessment reuses auto-merge's predicates instead.
- **Profiles by repository name**: a list of names would need a change for every repository and would name private repositories; the trusted state of each repository already declares its path.
- **Enforcing at once**: the guard revisions and the policy's conflicts above would have changed merges silently.
