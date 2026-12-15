# Inventory of the fast consistency tests

A test is light when it checks repository files only - sources, docs, contracts, lists, configs, migrations, packaged or generated files - against each other or a rule, needs no service, database, browser, Docker or network, and passes in seconds (CONTRIBUTING.md, "Heavy test suites").
The job `check` of `platform-pr-check` runs every test file on `tests/platform/light-consistency.json` before a merge into develop.
A test file that fits this rule and is on neither the list nor this inventory is added to the list and to `LISTED` of `tests/platform/test_light_consistency.py` by the change that finds it.

## The scan

Every file of `tests/platform` and every Vitest file of the web project `node` ran once without PostgreSQL and without network, on four CPUs.
87 files are light and on the list; the other files fall into these categories.

| Category | Files | Meaning |
| --- | --- | --- |
| postgres | 860 | needs the test PostgreSQL |
| logic | 698 | unit or behaviour test of code |
| network | 206 | needs a socket, loopback or the internet |
| fails-here | 29 | needs root, a tool or an install the job lacks |
| slow | 13 | passes, in more than 10 s |
| browser | 5 | needs Playwright and Chromium |
| git-history | 4 | needs `origin/develop` or GitHub |

## Consistency tests that stay heavy

These files pass without PostgreSQL and check repository files as well, but miss the rule in one point; the category names it, the seconds are the summed time of the scan.
A consistency test that needs the test PostgreSQL (for example `tests/platform/hub/test_read_log_complete.py`) is counted under postgres and not named here.

- `tests/platform/contracts/test_audit_details.py` - slow, 33.5 s: the hub enforces exactly the audit detail schemas of `contracts/audit/`.
- `tests/platform/contracts/test_schemas.py` - slow, 75.0 s: every contract schema is valid Draft 2020-12, closed and resolves its references.
- `tests/platform/test_affected_tests.py` - slow, 31.2 s: the tests a merge touches, through `scripts/affected_tests.py` on temporary repositories.
- `tests/platform/test_ci_start_rule.py` - slow, 32.4 s: the CI start rule in the workflows and the pinned gate script.
- `tests/platform/test_feature_switch_pins.py` - slow, 26.0 s: no test reads the shipped value of a feature switch.
- `tests/platform/test_release_gate.py` - slow, 106.0 s: the release gate workflow `platform-release-gate.yml`.
- `tests/platform/test_threadcheck.py` - slow, 10.5 s: the class check of `threadcheck.py` runs pytest in a subprocess.
- `tests/platform/hub/outbox/test_cut_transition_schema.py` - slow, 12.8 s: the hub's copy of the transition schema equals `contracts/outbox/objects.json`.
- `tests/platform/guest/test_schema.py` - slow, 12.7 s: every contract fixture validates against its schema.
- `tests/platform/guest/test_contract_version.py` - git-history, 1.6 s: the contracts of a guest version need `git merge-base origin/develop HEAD`.
- `tests/platform/test_legacy_untouched.py` - git-history, 15.1 s: the platform work changes no legacy file, judged against `origin/develop`.
- `tests/platform/test_runner_decisions.py` - git-history, 5.8 s: a device decides nothing the hub can decide, judged against `origin/develop`.
- `tests/platform/test_install_block.py` - network, 6.5 s: the installation block of the guide runs as written and downloads its tools.
- `tests/platform/doubles/model/test_packaged.py` - network, 1.2 s: the packaged scenarios run through the model double on a local socket.
- `tests/platform/contracts/test_github_app_form.py` - fails-here, 0.2 s: the App form of the credential body `github` needs `npm ci --prefix contracts`.
- `tests/platform/contracts/test_ts_harness.py` - fails-here, 0.0 s: the TypeScript harness of the contracts needs `npm ci --prefix contracts`.
- `tests/platform/images/test_golden_template.py` - fails-here, 0.0 s: the Lima template of the golden image needs `limactl`.
- `tests/platform/images/test_no_auto_updates.py` - logic, 0.1 s: besides the provisioning files it runs the check script on fake image roots.
- `tests/platform/runner/model/test_catalog.py` - logic, 0.0 s: besides the packaged catalog it tests the loader and the cost arithmetic.
- `tests/platform/runner/test_model_credentials_never.py` - logic, 0.1 s: besides the source scan it runs the handlers of the central executor.
- `tests/platform/hub/outbox/test_cut_bodies.py` - logic, 0.2 s: it validates the hub's body models on the contract fixtures.
- `tests/platform/tool/test_telegram_body.py` - logic, 0.1 s: it runs the tool's body builders on the contract fixtures, like `hub/outbox/test_cut_bodies.py`.
- `tests/platform/monitoring/test_ci_queue.py` - logic, 0.5 s: besides the alert file against the exporter it tests the exporter's code.
- `tests/platform/release/test_components.py` - logic, 7.5 s: besides the rules pinned to the builders it tests the builders' code.
- `web/tests/scripts/page-budget.test.ts` - logic, 0.0 s: besides the volume specs it tests the functions of the page budget.
- `web/tests/core/pulls/checks.test.ts` - logic, 0.0 s: it tests the body validators on literal bodies and reads no repository file.
