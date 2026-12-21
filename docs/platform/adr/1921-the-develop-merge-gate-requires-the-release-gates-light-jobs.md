# ADR-1921: The develop merge gate requires the release gate's light jobs

Status: Proposed (2026-12-21); amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 10 (which light checks a merge requires), [ADR-902](902-no-ci-before-review-1.md) (the gate dispatches `platform-static` for every pull request) and [ADR-1471](1471-a-merge-queue-on-develop.md) (its alternative "`static` as a second required check").

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: Every merge into `develop` requires both light jobs the release gate judges, `check` of `platform-pr-check` and `static` of `platform-static`, on exactly the merged head.
  The gate `ci after review 1` starts both for every pull request, a light test keeps the develop merge gate equal to the release gate's light set, and the branch rule of `develop` that a person applies requires both on an up-to-date head.
  A second light test keeps every automatic CI run of `staging` automatic on `develop` too.
  By the owner's decision only the light checks are mandatory before `develop`; the heavy suites stay manual and are judged on `staging`.
  By the owner's rule no CI run starts automatically for `staging` that does not also start automatically for `develop`.

(Numbered after its pull request, `adr/README.md`.)

## Owner decisions of 2026-12-21

- The heavy suites (final): only the light checks are mandatory before `develop`, exactly the light workflows the release gate judges (`platform-static.yml` with `static`, `platform-pr-check.yml` with `check`).
  The heavy suites `test`, `platform-runner`, `platform-web`, `platform-web-e2e` and `release suites` stay as they are: started by hand and judged on `staging` by the release gate.
- The rule for `staging`, in the owner's words: „auf staging darf es keine automatischen ci läufe geben die nicht auch auf develop automatisch sind“.
  In English: no CI run may start automatically for `staging` unless it also starts automatically for `develop`.

## Context

- On 2026-12-21 `develop` turned red in `check` and in `static` after #1892 and #1913 were merged.
- The rulesets of `develop`, `staging` and `main` held only the rules against deletion and forced pushes and the pull request rule, and no required status check, so GitHub merged a pull request into `develop` with no check at all.
- #1892 and #1913 were marked ready and merged by a person's account within six seconds each (13:32:11 and 13:32:17, 14:01:55 and 14:02:01 UTC), outside the hub's auto-merge, so no merge rule of the platform judged them.
- No Review 1 comment named their heads, so the gate `ci after review 1` dispatched neither light workflow; the heads carried only the skipped jobs of the canceller, which GitHub rolls up as success.
- The trusted `.github/pr-guard.json` required only `check` of `platform-pr-check` in `lifecycle`; `static` of `platform-static` counted only once it ran, since the gate started it only for the paths of its script.
- The release gate of `staging` -> `main` (`.github/workflows/platform-release-gate.yml`) judges `platform-static` and `platform-pr-check` (its table `LIGHT`) and the heavy suites `test`, `platform-runner`, `platform-web` and `platform-web-e2e` (its table `HEAVY`), which a person starts through `release suites`.
- So a change could reach `develop` that the release gate later refuses, and nothing between the two gates noticed the difference.

## Decision

1. The trusted `.github/pr-guard.json` requires both light workflows in `lifecycle.required_workflows` and their jobs `check` and `static` in `lifecycle.required_checks`.
   Every merge of the platform (`github.merge`, auto-merge, the hub's merge executor) reads that file, so a head whose `static` is missing, skipped, cancelled or still running is refused like one whose `check` is (`checks_rule=light_missing`, `light_failed` or `light_pending`).
   The rule needed no code change: `agent_runner.github.checks_rule` and its hub copy `agent_hub.automerge.rules.light` already judge every required workflow and check this way; tests with this repository's own file prove it for both.
2. The gate `ci-after-review-1.yml` dispatches `platform-static` for every pull request after Review 1, as it does `platform-pr-check`: a required job must never wait for a run that nothing starts.
   Its script's table `LIGHT` keeps its form; both entries are `None` (every change), and its SHA-256 pin in `tests/platform/test_ci_start_rule.py` is renewed, which needs a person's review.
   The CI budget is unchanged: the feature pull request's allocation already counted `static` at its two minutes (`tests/platform/test_ci_budget.py`).
3. What a feature pull request's dispatch runs covers what a push to `develop`, `staging` or `main` runs: `check` runs the web consistency and UI tests and the static checks of the web client and the E2E harness on a dispatch, `static` runs them on a push.
4. `tests/platform/test_develop_merge_gate.py`, a light consistency test, fails as soon as the develop merge gate and the release gate diverge.
   It reads the release gate's table `LIGHT` from its script, the job names of those workflows, the trusted lifecycle, the gate's `LIGHT` table and the branch rule of `develop` (`docs/platform/runbooks/ci-rules/develop.json`), and runs the light jobs' steps with stubbed commands for a push and a dispatch.
   No heavy suite is part of the develop requirement, by the owner's decision above.
5. The branch rule of `develop` (`docs/platform/runbooks/ci-rules/develop.json`) requires `check` and `static` from GitHub Actions (app 15368) with `strict_required_status_checks_policy` true, so GitHub merges only a head that is up to date with `develop` and has both green.
   Strict is the owner's decision, in the owner's words: "the develop ruleset must get required status checks for those exact check names (strict / up to date with develop, no bypass)".
   A person applies it as a ruleset of its own after this change is merged; it has no bypass actor, so no account, also not an owner's, merges past it.
   The same rule is advisable for `staging` and `main`; their files stay as they are until the owner decides.
   The up-to-date part lives only in this ruleset: the hub's merge rules get no rule of their own for it.
6. `tests/platform/test_staging_ci_parity.py`, a light consistency test, enforces the owner's rule for `staging`.
   It reads the triggers of every workflow (`push`, `pull_request`, `pull_request_target` and `merge_group` with their branch filters in GitHub's pattern syntax, `workflow_run` with its branch filter, every other automatic event as not tied to a branch) and compares them trigger by trigger: every automatic event that starts a workflow for `staging` must start it for `develop` too.
   For the light workflows the gate dispatches after Review 1, that dispatch counts as their pull-request start for `develop`; a pattern the test cannot read fails it loudly.
   Allowed by name is only `platform-release-source.yml`, which fails a pull request into `staging` that the release bot did not open and runs no test; the test asserts that it really starts for `staging` alone, so the list holds no dead entry.
   `auto-release-pr.yaml` and `platform-release-gate.yml` need no entry, since every trigger of theirs that reaches `staging` reaches `develop` too.
   Today only `platform-static.yml` and `platform-pr-check.yml` run tests automatically for `staging`, and both run on `develop` as well; the heavy suites start only by hand or as called workflows.

## Consequences

- A pull request into `develop` costs one more run of `static` (at most two minutes) when its change is outside the former paths of `platform-static`, for example a change of Markdown or of `web/` alone.
- With the strict rule a head behind `develop` cannot merge.
  The task's session takes `develop` in (`github.merge_base`), which gives a new head: it gets the reduced review of [ADR-1193](1193-reduced-review-of-merge-only-and-markdown-only-heads.md) for a merge-only head, and its light checks run again after its Review 1 comment.
  The hub does not bring a branch up to date itself; the task's session does.
  The default CI budget counts per push or update, so each new head stays within its 10 runner-minutes.
- A merge queue on `develop` (ADR-1471), switched on later, needs `static` on the event `merge_group` as well, or its ruleset must leave `static` out.
- The platform check `static` of `.agent/ci.json` keeps its paths (`STATIC_PATHS` of `scripts/agent_ci_check.py`); it is no check of the develop merge gate.

## Alternatives considered

- **Require the heavy suites before `develop`**: they would exceed the default CI budget of CONTRIBUTING.md and break the manual start of [ADR-863](863-heavy-suites-only-by-manual-start.md); the owner decided against it.
- **Require `static` only in the branch rule**: the hub's merges would still pass a head without `static`, and the rule and the hub would judge differently.
- **Keep the path prefixes and require `static` only for its paths**: a required check that a path filter skips can never pass, so every other pull request would wait forever.
- **An up-to-date rule in the hub**: the ruleset already decides it at GitHub for every merge, the hub's included, and a second rule could only diverge from it.
