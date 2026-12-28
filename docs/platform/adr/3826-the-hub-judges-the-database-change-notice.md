# ADR-3826: The hub judges the database change notice and requires the aggregate of the platform's light checks

Status: Accepted (2026-12-28), on the task order of that day: the hub merges finished pull requests of the private API repository by itself.
It amends the facts of auto-merge of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P5 for the repositories whose light checks the platform runs itself.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: For the private API repository the hub decides the check `Database change notice` itself from the pull request text and its changed files, with a copy of that repository's rule.
  A head of a repository whose light checks the platform runs needs the aggregate status `agent/ci` passed on the head.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The trusted `.github/pr-guard.json` of the private API repository requires its workflow of the notice with the check `Database change notice`.
- The platform runs the light checks of that repository itself (`agent_hub.coordinator.light.PLATFORM`: the statuses `agent/format`, `agent/checks` and their aggregate `agent/ci`).
  The hub dispatches no GitHub workflow of such a repository, and no runner takes its jobs.
- So the workflow never ran, and the hub's facts of every head said `checks` `failure` and `light_missing`.
  No finished pull request of the repository was ever merged by the hub, also one with both reviews clean and its three `agent/*` statuses green.
- Until now that missing run alone kept a head from merging whose light checks had not begun or had posted only a part.

## Decision

1. **The hub judges the control check.**
   `agent_hub.automerge.rules.database_notice` is a copy of the rule of the private API repository's notice script and of the workflow's treatment of a cut file list, in Python.
   A changed `migration/<name>.js` directly in `migration/`, not below `migration/seed/`, requires the exact line `⚠️ 🗄️ Attention: database change` in the visible text of the pull request; a rename counts under its old name too.
   A list of changed files that may be cut or did not read requires it as well.
   Text inside `<details>`, HTML comments, fenced, indented and inline code, an HTML tag's attributes and an image's alt text does not count, and the variation selector 16 is left out on both sides.
   A pull request into another base than `develop` passes, as the workflow passes it.
   The copy keeps JavaScript's behaviour exactly (its whitespace, `trim`, `.`, `$` and ASCII-only `/i`), and every case of that repository's test of the rule stands in its test, on synthetic fixtures with invented names.
   The expressions that could backtrack over a whole text are written out as scans, so a text of 64 KiB is judged in linear time.
2. **Where it applies.**
   `database_notice.CHECKS` names the repository, the workflow path and the check name; today the private API repository alone.
   The build of the facts judges the check for such a repository on every head from the text and the files it read itself, whether or not the trusted file still requires the workflow (a companion change of that repository takes it out of the required ones after the rollout).
   It needs no read of GitHub beyond those of the build.
3. **What a failed judgement does.**
   It is a failed check of the head, as a red run of that name would be: `checks` is `failure`, `red_checks` true, and the triage of a coordinated task says so, without a run to start again.
   The tree of the merge conditions names it with the reason `notice_missing`, and the job that fixes red checks tells the session to put the line into the text.
   What the light checks alone say stays beside it (`check_details.light`), so their start and their state never follow from the judgement.
4. **What a passed judgement does.**
   While the workflow has no run on the head, the judgement stands in for that run and its named check wherever the lifecycle is read: the required state, `light_missing`, `lifecycle_open`, the checks not started, `checks_running`, the triage and the light-check rule of the gate (`gate.light_passes` with `judged`).
   A failed judgement stands in for the run as well, as a red one.
   A run of the workflow that exists on the head decides as before; the judgement never lifts it.
   The judgement alone is no check that ran: a head with nothing else has the checks `none`.
5. **The aggregate of the platform's light checks.**
   A head of a repository of `light.PLATFORM` needs the status `agent/ci` (`light.STATUS`) on the head itself, whatever its lifecycle requires, also when that requires nothing.
   Without it `checks` does not pass, `light_missing` is true, and it is named as not started; pending or failed, it counts like every status.
   The names of the single checks (`agent/format`, `agent/checks`) are not required as well.
   `agent/ci` passes only when at least one check ran and every check of the head passed (`agent_runner.ci.aggregate`), and a check of the base that is renamed, or the setting `statuses` `aggregate`, would hold a required single name for ever.
   A repository in the setting `statuses` `checks` posts no aggregate: its heads stay held and named, which fails closed.
6. **Nothing new is dispatched.**
   `light_missing` was true on every head of the private API repository before; every reader of it already leaves a repository whose light checks the platform runs out of any start on GitHub (`agent_hub.prflow.plan`, `agent_hub.prflow.start`, `agent_hub.prflow.facts`), and the coordinator reads that repository's light checks from `agent/ci` (`coordinator.store.light_absent`).

## Consequences

- A finished head of the private API repository with `agent/ci` passed and no migration, or a migration with the line in its text, has `checks` `success`, and the hub's decision orders its merge.
- An edit of the pull request text changes GitHub's `updated_at` of the pull request, which moves `hub.core_pull.changed_at`, so the kept facts are stale and built again with the new text.
- When the private API repository changes its rule, this copy changes in the same way; its test holds the cases of the repository's test.
