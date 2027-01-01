# ADR-1276: Auto-merge only for changes that alter nothing in production

Status: Accepted (2026-12-15, rule of the owner; the decisions of section 9 taken on 2026-12-15 and 2026-12-16 under the owner's mandate of 2026-12-15, not by the owner, and reversible by the owner).
Corrected by the owner on 2026-12-16: the hub also merges bug fixes and features behind a feature switch (section "Correction of 2026-12-16").
Changed by the owner on 2026-12-24: the class holds no merge into an allowed base back any more (section "Amendment (2026-12-24)").
Extends [ADR-695](695-auto-merge-per-task-and-pull-request.md) (auto-merge per task and pull request), its addendum of 2026-12-14 (the classes) and the owner decision of 2026-12-14 (merge by default); it weakens no condition of them.
Builds on [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) (no merge without Review 1 and a defect-free Review 2 of the merged head) and follows [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (rule E-88: coordination runs on the hub only).
Amended on 2026-12-27 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a head whose merge of the base conflicted in nothing but Markdown and CSV files keeps its Review 1 and Review 2; every other resolved conflict needs its own, as the sections below say.
A head whose own commits change nothing but CSV files keeps them as well ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no (ADR-695 recorded the deviation of automatic merges)
- Summary: The hub merges a pull request automatically only when its head is in a class that changes nothing in production: tests only, a new feature completely behind a feature switch that is off in production, or a bug fix.
  This holds for every candidate, whatever the pull request's setting, the task's working mode or the workgroup switch say, in every workgroup of every organization of the platform.
  Changed by [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (2026-12-16): a pull request a person's merge order covers needs no class.
  Built now: the class gate on the hub with the class `tests` (and the Markdown records of tests) that the device already reports; a head in no class waits "Auto-merge: waiting - not_eligible: <reason>" and a person merges it.
  The classes `feature_off` and `bugfix` are decided by the hub once it reads the facts of a pull request itself (ADR-1316, work package P5); until then a person merges such a pull request.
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
- The same day the owner set rule E-88 ([ADR-1316](1316-hub-work-runs-only-on-the-hub.md)): every GitHub read for coordination, the auto-merge facts among them, runs on the hub, and no change may add coordination to the runner device.

## Decision

### 1. Switches per pull request, task and workgroup stay as they are

- Per pull request `on`, `off` or `inherit` ([ADR-695](695-auto-merge-per-task-and-pull-request.md) §1): in the web's pull request view (the task's tab and the workgroup's "Pull requests" page), with the agent tool `pr auto-merge --task <t> --pr <n> on|off|inherit`, and through `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`.
- `off` always wins: a link set `off` is never a candidate, whatever the task's mode, the workgroup switch or the class say (`agent_hub.automerge.store.Link.candidate`).
- A session may only set `off`.
- The switches are necessary, never sufficient: none of them lets a head in no class merge.

### 2. The classes

A head is in exactly one of these classes, or in none:

- `tests`: every changed path is a test file of the class `tests` of the trusted `.github/auto-merge.json`.
  `markdown` stays a part of it: the acceptance, measurement and manual-check records of the class `markdown` are the written results of tests (decision P1 of section 9).
- `feature_off`: a new feature completely behind a feature switch that is off in production, and nothing that runs differently while the switch is off (no unswitched job, query rework or data backfill).
- `bugfix`: the change fixes a proven wrong behaviour and adds no new function.

Everything else is in no class: a feature that is on in production, a migration or a backfill, a change of CI, deploy or dependencies, a refactoring, a mix of a class with anything else.

### 3. How the class is decided

- **Now:** the hub decides the class gate (`agent_hub.automerge.conditions`: `CLASSES`, the condition `not_eligible`) on the class the watching device already reports from the trusted `.github/auto-merge.json` and the changed paths for a link left `inherit` with its task's mode off (`by_class` in the assignment, as on develop; ADR-695 addendum of 2026-12-14).
  The hub asks no device for more: no new read, decision or notice on the device (rule E-88).
  A link set `on` or of a task with the mode reports no class, so its head waits `not_eligible` with `not_asked` until the hub reads the class itself (P5); setting it back to `inherit` lets the hub merge it by its class.
  `tests` and `markdown` are therefore decided by the paths alone, by the repository's own patterns.
- **With P5 of ADR-1316:** when the hub reads the facts of a pull request itself (its reader of ADR-1137), it decides `feature_off` and `bugfix` there, by machine as far as possible:
  - a declaration in the pull request's text, exactly one line `Auto-merge class: <class>`, and for `feature_off` one line `Feature flag: <name>` per switch;
  - every changed path in the class's `paths` of the trusted file (no migration, no CI, deploy or dependency file; for a bug fix no feature switch and no contract);
  - for `feature_off`: each named switch exists in `src/agent_hub/features.json` and is `false` for `prd` at the head and at the base, no other switch goes on for `prd`, and the change reads the switch in a code file;
  - for `bugfix`: a changed test of the class `tests` as the regression test;
  - a confirmation by the counted Review 1 and Review 2 comments of the head, each naming the class; whether a feature is completely behind its switch, and whether a bug fix fixes a proven wrong behaviour without a new function, is part of both reviews, and a wrong class is a defect of the review.

Why this split:

- The class gate itself is a decision of the hub, which E-76 and E-88 ask for, and it fails closed at once: no switch can merge a production change any more.
- The checks of `feature_off` and `bugfix` need reads of GitHub (the switch file at two commits, the patches, the text and the review comments); built on the device they would add coordination to the runner, which rule E-88 forbids, and they would spend the bucket whose exhaustion caused the incident of ADR-1316.
- A class the hub does not decide yet is no class: such a pull request is merged by a person, which is what the rule asks for every change in doubt.

### 4. Fail closed and visible

- A head in no class is no merge, also with every other condition met.
- A candidate whose head is in no class waits `not_eligible`, checked right after the reasons without facts (ADR-1316 P5: `read_throttled` to `not_read_yet`, and `unread` of a previous hub) and before every other condition, so a head that can never merge shows why at once.
- The link answer carries `class_reason` only while it waits so: `no_class` when the device reported the head in no class, `unread` when a link the hub asked reported none (a runner before the classes), `not_asked` for a link set `on` or of a task with the mode.
  The web and `pr show` of the agent tool show "Auto-merge: waiting - not_eligible: <reason>"; the reason is audited on the task (`pr.auto_merge`, event `waiting`).
- The task's session is not told of `not_eligible`: the device writes the notices of auto-merge today, and a new notice there is coordination on the runner; the hub tells it once it writes the notices itself (ADR-1316, P4).
- The hub marks no draft in no class ready and starts no light checks for it (`ready_wanted`, `dispatch_wanted`): a person merges it.

### 5. Organization level

The hub applies the rule to every candidate of every workgroup, so it holds in every workgroup of the organization DFX and of every other organization of the platform, without a setting (decision P3).
No workgroup, task or pull request setting can lift it.

### 6. Where it is built

- Hub: `agent_hub.automerge.conditions` (`not_eligible`, `CLASSES`, `CLASS_REASONS`, `class_reason`), `agent_hub.automerge.store` (`class_reason` with the state, the view and the audit), migration `20261216021500_auto_merge_class_reason`.
- Device: unchanged.
- Contracts: `contracts/changes/ADR-1276.md`.
- Clients: the web's auto-merge line and the agent tool's `pr show` show `not_eligible: <reason>`.
- Repository: the rule in CONTRIBUTING.md and the runbook [auto-merge](../runbooks/auto-merge.md).

### 7. Open pull requests

- **#1228** (merged: the hub merges every finished pull request by itself): this ADR is the class gate that #1228 needs.
  Together they read: the hub merges every finished pull request into `develop` by itself, if and only if its head is in a class of section 2 (decision P2).
- **#1088** (fixes conflicts automatically): a resolved conflict is a new head; it needs its own Review 1 and Review 2 and its own class, and it merges automatically only in a class.
  The class reads the pull request's own changed paths, so the base's files that a merge commit brings in add nothing to them.

### 8. Consequences

- A pull request that changes production behaviour - a feature that is on, a migration, a configuration - always stays with a person, also with auto-merge switched on.
- Until P5, bug fixes and features behind a switch that is off are merged by a person as well; only tests-only pull requests merge automatically.
- Switching a feature on in production is never automatic: the pull request that sets its `prd` to `true` is in no class.

## 9. Decisions on the open questions

The rule itself is the owner's, quoted in the owner's words under "Context" and in CONTRIBUTING.md.
The owner did not answer the questions P1 to P4: P1, P2 and P3 were decided by the orchestrator on 2026-12-15 (22:15 CET) under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone), and the owner may reverse each of them.

- #: P1
  - Question: May the class `markdown` (only acceptance, measurement and manual-check records) stay as a part of the tests?
  - Proposal: yes, those records are written test results and change nothing in production
  - Decision (2026-12-15): yes, decided by the orchestrator under the owner's mandate of 2026-12-15; the owner may reverse it
- #: P2
  - Question: May a pull request in one of the classes merge without a setting `on` or the task's mode, under the workgroup switch, as the merge by default of 2026-12-14 has it?
  - Proposal: yes for all classes; `off` on the pull request always stops it
  - Decision (2026-12-15): yes, decided by the orchestrator under the owner's mandate of 2026-12-15; the owner may reverse it
- #: P3
  - Question: The rule was built for every organization of the platform, which is stricter than DFX alone; keep it so?
  - Proposal: yes, no organization gets automatic merges of production changes
  - Decision (2026-12-15): keep it as it is, so the rule stays built for every organization, decided by the orchestrator under the owner's mandate of 2026-12-15; the owner may reverse it
- #: P4
  - Question: A link set `on`, or of a task with the mode, reports no class (the device reads it only for a link left `inherit`, and reading it for more links is new coordination on the runner, rule E-88): should such a link wait until the hub reads the class itself (P5), or may the device read the class for it too?
  - Proposal: it waits `not_eligible` (`not_asked`); rule E-88 of the owner is not weakened, the merge by default makes `inherit` the normal setting, and setting a link back to `inherit` lets the hub merge it by its class
  - Decision (2026-12-16): as proposed, taken by the task's session under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone); the owner may reverse it, and P5 removes the case

## Addendum of 2026-12-16: the hub decides the class of every link (ADR-1316 P5)

[ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P5 ([#1325](https://github.com/DFXswiss/agent/pull/1325)) lets the hub build the facts of every candidate's head itself, the class among them (`agent_hub.automerge.hubfacts.change_class`, the hub's copy of the device's class rule with its parity test).
This removes the case of decision P4, as section 3 and decision P4 foresaw ("P5 removes the case"):

- Section 3 "Now": the class gate reads the class of the hub's own facts, no longer the class the watching device reported; the device reads no facts and no class any more.
- A link set `on` or of a task with the mode is decided by its class like a link left `inherit`: a head in a class may merge, a head in no class waits `not_eligible: no_class`.
- Section 4: `not_asked` and `unread` remain only for facts the hub kept without a class (`not_asked` for a link set `on` or of a task with the mode, `unread` for a link left `inherit`); the hub builds a class with every set of facts, so they are not expected any more.
- `by_class` stays for a link left `inherit` with its task's mode off: the hub's order of such a link names the class (`change_class`), and the device's merge comment names it.
- Section 6 "Device: unchanged" holds for the class gate itself; the device's facts read, the class read among it, is removed by ADR-1316 P5.

The rest of this ADR stays: the classes, `not_eligible` before every other condition, `off` always wins, and `feature_off` and `bugfix` are not built yet, so a person merges such a pull request.

## Correction of 2026-12-16: bug fixes and switched features merge too

The owner, 2026-12-16, verbatim:

> ich habe nicht gesagt nur test pr automatisch, bug fixes und features hinter einem feature schalter soll er auch direkt mergen

The owner's rule of 2026-12-15 already named the three classes; this ADR built only `tests` and left `bugfix` and `feature_off` to a person (sections 3 and 8, the addendum above).
After the merge of #1276 (2026-12-16, 03:36 UTC) almost no pull request of this repository was merged by the hub from about 09:00 UTC on (about 45 merges in the night before), as measured by the orchestrator on 2026-12-16.
That was narrower than the owner decided, and it is corrected here; the sections above stay as they were written and are read with this correction.

The owner, 2026-12-16, about how the kind of a pull request is decided, verbatim:

> der hub hat keine inteligenz, der kann nicht die art von einem pr erkennen

- The hub merges into `develop`, once every other condition of ADR-695 §3 and ADR-1153 holds on the head, every pull request whose head is in one of the classes `tests` (with `markdown`), `bugfix` or `feature_off`.
- The hub never judges the kind of a change.
  The intelligent parties judge it: the authoring session declares the class, and Review 1 and Review 2 each confirm or reject it at the head; a wrong class is a defect of the review (REVIEW.md).
- The hub checks only mechanical facts (`agent_hub.automerge.declared`, built into `hubfacts.build` on the hub's reader, rule E-88):
  - the declaration: exactly one class in lines `Auto-merge class: bugfix`, `feature_off` or `tests` in the pull request's text, and for `feature_off` one line `Feature flag: <name>` per switch (`class_declaration`);
  - the confirmation: the counted Review 1 and Review 2 comment of exactly the head each hold one line `Auto-merge class confirmed: <class>` naming the declared class (`class_unconfirmed`); both must be clean on the head (the conditions `review1` and `review2`), and a text changed after the reviews is never merged on, since the confirmations belong to the reviewed head;
  - the paths: `tests` only where the paths of the trusted `.github/auto-merge.json` make the head `tests`; for `bugfix` and `feature_off` no changed CI, deploy, image, dependency or lock file and no file of a migration series, and for a bug fix no switch file and no contract (`class_paths`); the protected paths stay a condition of their own (`protected_path`);
  - `bugfix`: a changed test of the class `tests` and a changed file beside the tests (`bugfix_without_test`), a path fact; that the test fails without the fix is judged by both reviews;
  - `feature_off`: every value of `stg` and `prd` in `src/agent_hub/features.json` stays as it was at the merge base, a new switch is off there, and every named switch is off there at the head (`switch_on`); the file reads and every named switch exists (`switch_unread`); that the feature is completely behind its switch is judged by both reviews.
- Section 2 is read so: `feature_off` is a feature behind a switch that stays off on staging and production in this pull request (the owner's words "hinter einem feature schalter"; the task's decision to guard `stg` as well as `prd`, since a merge into `develop` reaches staging with the next release pull request).
- Never automatic, as before: a change that switches a feature on (or off) for staging or production, a change of a protected path, and anything into `staging` or `main`.
- A head whose declared class does not hold waits `not_eligible`, and `class_reason` names why (`class_declaration`, `class_unconfirmed`, `class_paths`, `bugfix_without_test`, `switch_on`, `switch_unread`), on the link, in `pr show` and in the audit; a pull request that declares nothing waits `no_class` as before.
- Section 3 "With P5" is built with these differences: the reviews confirm the class with a line of their own outside the machine block, whose keys the guard keeps closed; the hub does not read whether a changed code file reads the switch, since that is a judgement the reviews make.
- The path exclusions live in the protected hub module, not in `.github/auto-merge.json`: the classes of that file are classes of paths alone, and a declared class is no class of paths.
- Section 8 "Until P5, bug fixes and features behind a switch that is off are merged by a person as well" no longer holds.
- The device's merge comment names only `markdown` and `tests`: the order carries `change_class` only for those, since a new word in the order would need a new runner version (ADR-1299); the class of a `bugfix` or `feature_off` merge is in the audit (`change_class`).
- Status of 2026-12-21 (WP-29a, RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): no device merges any more, so no order to a device names the class and no merge comment is posted (here and in the point on `by_class` above).
  The class stays in the audit (`change_class` of the rows `pr.auto_merge`), and `by_class` only marks that the link is decided by its class.
- Waiting pull requests: the hub rebuilds the facts of every candidate at least every 5 minutes (`hubfacts.REBUILD_S`) and after every new review comment, so a finished bug fix or switched feature merges without a new push once its text carries the declaration and Review 1 and Review 2 of its head confirm it.
- The merge itself stays the hub's work: no session merges (the central merge order of the hub, a task of its own).
  Since [ADR-1905](1905-an-authorized-agent-marks-ready-and-asks-the-hub-to-merge.md) (2026-12-21) an authorized session asks the hub's executor for the merge of a pull request in no class, under its task owner's grant; the classes decide only the hub's own merges.
- Built in: `agent_hub.automerge.declared`, `hubfacts.head_class`, `conditions.CLASSES` and `CLASS_REASONS`, migration `20261216185925_auto_merge_declared_classes`, `contracts/changes/ADR-1276.md`, the web client's and the agent tool's lists of class reasons.

## Addendum of 2026-12-21: the feature switch files of DFXswiss/app (#1908)

The check of `feature_off` above names the switch file of this repository, `src/agent_hub/features.json` (`features/v1`, snake_case names).
The hub applies it to every repository, so a genuine `feature_off` pull request of DFXswiss/app, whose switches are camelCase names in one flat file per environment (`src/config/features/<env>.json`, read only through `src/config/feature-flags.ts`, CONTRIBUTING.md of DFXswiss/app), always waited `class_declaration` (the name) or `switch_unread` (the file).
The owner asked on 2026-12-21 for narrowly scoped support of that existing format, within every rule of this ADR and of ADR-1433, without a shadow switch and without any rule a pull request writes.

- The layout of the switches is a constant of the protected hub module (`declared.LAYOUTS`), chosen by the repository's full name (without case), never by a file of the pull request or of the repository.
  DFXswiss/app has the layout `app`; every other repository keeps the layout `features/v1` unchanged.
- Layout `app`:
  - a switch name is `[a-z][A-Za-z0-9]{0,63}` (camelCase, as `FEATURE_FLAG_NAMES` has it); any other name is `class_declaration`;
  - the guarded values are `src/config/features/stg.json` for `stg` and `src/config/features/prd.json` for `prd`.
    Each is a JSON object without a repeated key whose every value is `true` or `false`, and both name the same switches - else the files do not read (`switch_unread`);
  - the rules of `feature_off` stay as above: every declared switch exists and is `false` in both files at the head.
    When the pull request changes either file (also by a rename or a deletion), no value of either changes against the merge base, a new switch is `false` in both and a removed one was `false` in both (`switch_on`, `switch_unread`);
  - `src/config/feature-flags.ts` decides which file an environment loads, so a declared class may change it only inside the list `FEATURE_FLAG_NAMES`.
    Read at the head and at the merge base, the file outside the lines between `export const FEATURE_FLAG_NAMES = [` and `] as const;` is identical, and every line inside is one entry `'<name>',` with an optional `//` comment that no line terminator of JavaScript ends early.
    Else the head is `class_paths`, and a file that does not read is `switch_unread`;
  - the production build runs more than the switch files: `scripts/build.sh` chooses the environment's file, and `npm run build` runs `scripts/generate-version.js` and `react-app-rewired`, which loads `config-overrides.js` and further files of `scripts/`.
    So neither declared class changes a file of `scripts/`, an environment file (`.env*`) or a file at the top of the repository other than a Markdown file (`config-overrides.js`, `tsconfig*.json`, `postcss.config.js`, `tailwind.config.js`, `.npmrc` and the like), beside `EXCEPT` (`class_paths`);
  - the build resolves `./config/feature-flags` with `.web.mjs`, `.mjs`, `.web.js`, `.js` and `.web.ts` before `.ts`, so a sibling file would replace `feature-flags.ts` unseen.
    Neither declared class changes a path `src/config/feature-flags*` or below `src/config/feature-flags/` other than `feature-flags.ts` itself, nor a path below `src/config/features/` other than a `.json` file directly there (`class_paths`);
  - production is also built by hand on file systems without case (`scripts/deploy-prd-by-hand.sh` on macOS), where `Prd.json` is `prd.json`, so the path rules of the layout hold without case and only exact lower-case paths are allowed there (`class_paths`);
  - a bug fix changes neither `src/config/features/**` nor `src/config/feature-flags.ts` (`class_paths`), as it changes no switch file in this repository.
- Unchanged: the declaration and confirmation lines, both reviews confirming the class on exactly the head, the protected paths, `EXCEPT`, the migration fact, the reasons (`REASONS`, no new one, so no contract and no client changes), the class `tests` decided by the trusted `.github/auto-merge.json` alone, the merge executor, its account and every condition of ADR-695 §3, ADR-1153 and ADR-1433.
  `dev.json`, `loc.json` and `test.json` are not guarded, as `dev` and `local` are not for `features/v1`.
- Reads: a `feature_off` head of DFXswiss/app reads both switch files at the head, both again at the merge base when it changes one of them, and `feature-flags.ts` at the head and at the merge base when it changes that file - at most six file reads, four more than the two of `features/v1`, and the one comparison of the base with the head both layouts make.
  They run in the hub's background build of the facts (`hubfacts.build`, rule E-88); no API request path, endpoint or SQL statement changes (ADR-1191).
- Built in: `agent_hub.automerge.declared` and `tests/platform/hub/automerge/test_declared_app.py` (with the switch files and `feature-flags.ts` of DFXswiss/app `develop` at 4ac2568 as fixtures below `tests/platform/hub/automerge/fixtures/app/`); the runbook auto-merge and CONTRIBUTING.md name the layout.
- Alternatives considered: a switch file or layout named by the repository itself (a rule a pull request could write, rejected); a converted copy of the app's switches in `features/v1` (a shadow switch, rejected); reading the patch of `feature-flags.ts` instead of the two files (a cut patch and lines outside the list are harder to fail closed, rejected).

## Amendment (2026-12-24): the class holds no merge into an allowed base back

The owner, 2026-12-24, verbatim:

> das naming ist falsch. der hub muss immer alles sofort mergen wenn die bedingungen erfüllt sind. ich bitte den hub nicht um einen merge. es ist sein job zu mergen

This is the owner's change of the rule of 2026-12-15, for merges into an allowed base (`develop`), while the hub's switch `hub_self_merge` is on.

- `not_eligible` holds no pull request back: a head in no class, or one whose declared class does not hold, merges once every other condition holds, as a pull request a merge order covers does since ADR-1433.
- The class stays recorded information: the hub still decides it as above, keeps it in the facts and writes it into the audit.
- No other condition changes: Review 1 and Review 2 of exactly the head, the checks, no conflict, no change request, the protected paths, forks, the freeze, `off` and a person's draft hold hold as before (ADR-695 §3, ADR-1153).
- A finished draft is taken out of draft by the hub itself once both reviews are recorded at its head (`docs/pull-request-lifecycle.md`, "The hub merges by itself"); that it also waited for the sessions at work on it is superseded by the amendment below.
- Nothing changes for a release pull request into `staging` or `main`.
- Where the organization's setting, or since 2026-12-30 an admin's release of the pull request or its task, lets Review 2 follow the merge, as for `develop` of DFXswiss/agent, Review 1 and the green checks decide, as long as no review has recorded a merge blocker at the head ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md), amendments of 2026-12-24, 2026-12-26 and 2026-12-27).
- Built in: `agent_hub.automerge.selfmerge`, `conditions.Conditions.self_merge` and `review2_after`, `hubdecide._FINISHED_DRAFTS` and `_REVIEWED_ONCE`, migration `20261224130000_core_pull_finished_draft`.
- Off, every decision is as before this amendment.
- Added on 2026-12-30: `docs/a38.md`, "Which reviews Ready and a merge need", alone says which reviews a merge needs and what decides it; a value named here is the one of its date.

## Amendment (2026-12-26): only for the pull requests of an admin

The owner decided on 2026-12-26 that the hub merges by itself only the pull requests a task of an admin of the organization created, in every repository ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-26, with the owner's words).

- Every other pull request waits `not_admin`, also in a class: a class authorizes the merge of an admin's pull request only.
- An admin's finished draft is taken out of draft and merged at once, also while a session still works on it.
- A merge order needs neither an admin's pull request nor a class, as before.

## Alternatives considered

- **The checks of `feature_off` and `bugfix` on the device**: drafted first in this pull request; Review 1 found them to be new coordination on the runner, which rule E-88 forbids; moved to P5 on the hub.
- **A label or a field in the pull request's text alone**: a self-declaration anyone can write; kept only as the declaration that the hub checks and the reviews confirm.
- **A classification by a model on the platform**: not reproducible and not reviewable; rejected.
