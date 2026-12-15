# ADR-1276: Auto-merge only for changes that alter nothing in production

Status: Accepted (2026-12-15, rule of the owner; the decisions of section 9 taken on 2026-12-15).
Extends [ADR-695](695-auto-merge-per-task-and-pull-request.md) (auto-merge per task and pull request), its addendum of 2026-12-14 (the classes) and the owner decision of 2026-12-14 (merge by default); it weakens no condition of them.
Builds on [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) (no merge without Review 1 and a defect-free Review 2 of the merged head).

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60)
- Deviates from DESIGN.md: no (ADR-695 recorded the deviation of automatic merges)
- Summary: The hub merges a pull request automatically only when its head is in a class that changes nothing in production: tests only, a new feature completely behind a feature switch that is off in production, or a bug fix.
  This holds for every candidate, also when the pull request's setting, the task's working mode or the workgroup switch is on, in every workgroup of every organization of the platform.
  The class is checked by machine on the watching device: the changed paths, the pull request's text, the repository's feature switches, and a confirmation by Review 1 and Review 2 of exactly that head.
  A head in no class does not merge, and the pull request shows why: "Auto-merge: waiting - not_eligible: <reason>".
  The switch per pull request stays as it is (`on`, `off`, `inherit`), and `off` always wins.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-15, verbatim:

> Auto-Merge ist grundsätzlich etwas, das man auch auf PR-Ebene ein- oder ausschalten können muss, und es soll nur stattfinden, wenn es nicht produktiv etwas verändert.
> Auto-Merge ist nur für Tests, Funktionen hinter einem deaktivierten PRD-Schalter oder Bugfixes.

The rule applies to the organization DFX, for all of its workgroups.

What existed before this decision:

- ADR-695 merges a pull request once every condition of its §3 holds on exactly the current head.
- Since the owner decision of 2026-12-14 ([#1228](https://github.com/DFXswiss/agent/pull/1228), "merge by default") every link a person did not set `off` is a candidate, and the class of the head (`markdown`, `tests`, `none`) decided nothing.
  The hub merged every finished change: a new feature that is on in production, a migration, a backfill.
- [#1088](https://github.com/DFXswiss/agent/pull/1088) resolves conflicts of task pull requests automatically; a resolution is a new head, which needs its own reviews and its own class.

## Decision

### 1. Switches per pull request, task and workgroup stay as they are

- Per pull request `on`, `off` or `inherit` ([ADR-695](695-auto-merge-per-task-and-pull-request.md) §1): in the web's pull request view (the task's tab and the workgroup's "Pull requests" page), with the agent tool `pr auto-merge --task <t> --pr <n> on|off|inherit`, and through `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`.
- `off` always wins: a link set `off` is never a candidate, whatever the task's mode, the workgroup switch or the class say (`agent_hub.automerge.store.Link.candidate`: `off` is neither `wanted` nor `by_class`).
- A session may only set `off`.
- The switches are necessary, never sufficient: none of them lets a head in no class merge.

### 2. The classes

A head is in exactly one of these classes, or in none:

- `tests`: every changed path is a test file of the class `tests` of the trusted `.github/auto-merge.json` (as since the addendum of 2026-12-14).
  `markdown` stays a part of it: the acceptance, measurement and manual-check records of the class `markdown` are the written results of tests (decision P1 of section 9).
- `feature_off`: a new feature completely behind a feature switch that is off in production.
- `bugfix`: the change fixes a proven wrong behaviour and adds no new function.

Everything else is in no class: a feature that is on in production, a migration or a backfill, a change of CI, deploy or dependencies, a refactoring, a mix of a class with anything else.

### 3. How the class is decided and proven

As much as possible by machine, on the watching device (ADR-820: the device measures, the hub decides), with the reviews as the confirmation of what no machine can judge:

1. **Paths** (all classes): the full list of changed paths at the head, both paths of a rename, from GitHub; a list GitHub may have cut is in no class.
   `tests` and `markdown` are decided by the paths alone.
   `feature_off` and `bugfix` take only the paths their class's `paths` match and its `except` does not; `DFXswiss/agent` leaves out migrations (`**/migrations/**`, `**/*.sql`), the legacy client and the guard, the guest, build configuration and, for a bug fix, the feature switches and the contracts.
2. **Declaration** (`feature_off`, `bugfix`): exactly one class in lines `Auto-merge class: <class>` of the pull request's text, usually as a further line of `Production impact` (CONTRIBUTING.md "Pull request text" allows further lines there).
   No line is `undeclared`, a value that is no class or two different values are `declaration_invalid`.
3. **Feature switches** (`feature_off`): one to eight lines `Feature flag: <name>`.
   In the repository's switch file of the schema `features/v1` (`flags.file`, for `DFXswiss/agent` `src/agent_hub/features.json`) each named switch exists at the head (`flag_missing`) and is off in the production environment (`flags.environment`, `prd`) at the head and at the base (`flag_on`).
   The change switches no other feature on in production and removes none that was on (`features_changed`).
   Each named switch appears as a word in a line the change adds outside the switch file and the tests (`flag_unused`): the new code reads the switch.
4. **Regression test** (`bugfix` with `regression_test`): at least one changed path is a test file of the class `tests` (`no_regression_test`).
5. **Confirmation** (`feature_off`, `bugfix`): the counted Review 1 comment and the counted Review 2 comment of exactly that head each name the declared class once in a line `Auto-merge class: <class>` (`unconfirmed` otherwise).
   The reviewers confirm only what is true; whether a feature is completely behind its switch (no unswitched job, query rework or backfill that runs while it is off), and whether a bug fix fixes a proven wrong behaviour without a new function, is part of Review 1 and Review 2 ([docs/a38.md](../../a38.md)): a wrong declaration is a defect, and a Review 2 with a defect never merges (ADR-1153).

Why this design:

- The paths and the switches are facts no author can talk around: a migration or a switch that is on stops the merge whatever the text says.
- The declaration makes the author's claim explicit and visible on the pull request.
- The confirmation binds the claim to the reviewed head: the review comments name the head, so a text edited after the reviews needs reviews that confirm the new class, and a new head needs new reviews anyway (ADR-695 §3, ADR-1153).
- The patterns and the switch file are the repository's own (`.github/auto-merge.json`, a protected path of ADR-695 §4), so every repository of the organization sets its own conventions, and a repository without the file has no class and nothing of it merges automatically (fail closed).

### 4. Fail closed and visible

- A head in no class is no merge, also with every other condition met.
- A candidate whose head is in no class waits `not_eligible`, and the device's reason is shown with it: "Auto-merge: waiting - not_eligible: <reason>" in the web, in `pr show` of the agent tool and in the link answer (`class_reason`); the reason is audited on the task (`pr.auto_merge`, event `waiting`).
- `not_eligible` is checked right after `unread`, before every other condition, so a head that can never merge shows why at once.
  Only `unconfirmed` is checked after `review2`: a head whose class only lacks the reviews' confirmation shows `guard`, `review1` or `review2` first.
- The hub marks no draft in no class ready and starts no light checks for it (`ready_wanted`, `dispatch_wanted`): a person merges it.
- A reason the device cannot read (a file, a list or a switch file that does not read) is `unread`, never a pass.

### 5. Organization level

The hub applies the rule to every candidate of every workgroup, so it holds in every workgroup of the organization DFX and of every other organization of the platform, without a setting.
No workgroup, task or pull request setting can lift it.

### 6. Where it is built

- Hub: `agent_hub.automerge.conditions` (`not_eligible`, `CLASSES`, `CLASS_REASONS`), `agent_hub.automerge.store` (`by_class` for every candidate, `class_reason` with the state, the view and the audit), migration `20261215105049_auto_merge_class_reason`.
- Device: `agent_runner.github.automerge` (`classify`, `declaration`, `declared_flags`, `switch_reason`, `used`, `confirmation`).
- Contracts: `contracts/changes/ADR-1276.md`.
- Clients: the web's auto-merge line and the agent tool's `pr show` show `not_eligible: <reason>`.
- Repository: the classes `feature_off` and `bugfix` in `.github/auto-merge.json`; the rule in CONTRIBUTING.md (**Auto-merge**), in [docs/a38.md](../../a38.md) for the reviewers and in the runbook [auto-merge](../runbooks/auto-merge.md).

### 7. Open pull requests

- **#1228** (merged: the hub merges every finished pull request by itself): this ADR is the class gate that #1228 needs.
  Together they read: the hub merges every finished pull request into `develop` by itself, if and only if its head is in a class of section 2.
  The default of #1228 decides which links are candidates, this ADR decides which heads of them may merge (decision P2).
- **#1088** (fixes conflicts automatically): a resolved conflict is a new head; it needs its own Review 1 and Review 2 and its own class, and it merges automatically only in a class.
  A merge commit that brings the base into the branch adds the base's paths to no class, because the class reads the pull request's own changed paths.

### 8. Consequences

- A pull request that changes production behaviour other than through a bug fix - a feature that is on, a migration, a configuration - always stays with a person, also with auto-merge switched on.
- Authors of a bug fix or of a switched-off feature write two or three lines more into the pull request's text, and reviewers confirm the class in their comments.
- A runner before this ADR reads the new `.github/auto-merge.json` as no classes and merges nothing automatically until it is updated (fail closed).
- Switching a feature on in production is never automatic: the pull request that sets its `prd` to `true` is in no class.

## 9. Decisions of the owner

The owner answered on 2026-12-15 (22:15 CET): "P1 yes, P2 yes, P3 keep as it is".

- #: P1
  - Question: May the class `markdown` (only acceptance, measurement and manual-check records) stay as a part of the tests?
  - Proposal: yes, those records are written test results and change nothing in production
  - Owner's answer (2026-12-15): yes
- #: P2
  - Question: May a pull request in one of the classes merge without a setting `on` or the task's mode, under the workgroup switch, as the merge by default of 2026-12-14 has it?
  - Proposal: yes for all classes; `off` on the pull request always stops it
  - Owner's answer (2026-12-15): yes
- #: P3
  - Question: May the rule hold for every organization of the platform, which is stricter than DFX alone?
  - Proposal: yes, no organization gets automatic merges of production changes
  - Owner's answer (2026-12-15): keep it as it is

## Alternatives considered

- **A label or a field in the pull request's text alone**: a self-declaration anyone can write; rejected as the only proof, kept as the declaration that the machine checks and the reviews confirm.
- **A classification by a model on the platform**: not reproducible and not reviewable; rejected.
- **Running the regression test against the base** to prove that it fails without the fix: the strongest proof of a bug fix, but it needs a test run per head on the device; left for later, the reviews confirm it until then.
