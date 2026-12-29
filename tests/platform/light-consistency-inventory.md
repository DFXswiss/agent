# Inventory of the fast consistency tests

A test file is light when it checks repository files - sources, docs, contracts, lists, configs, migrations, packaged or generated files - alone, together with the code they describe or through a double on the loopback interface, needs no PostgreSQL, browser, Docker or internet, and passes in at most 20 s in one process (CONTRIBUTING.md, "Heavy test suites").
The parts of `platform-pr-check`, before its required job `check`, run every test file on `tests/platform/light-consistency.json` before a merge into develop.
A test file that fits this rule and is on neither the list nor this inventory is added to the list and to `LISTED` of `tests/platform/test_light_consistency.py` by the change that finds it.

## The scan

The files of `tests/platform` and the Vitest files of the web project `node` ran once each without PostgreSQL and with only the loopback network, 1974 of the 1982 test files there at the time of this change.
109 files are light and on the list; the other scanned files fall into these categories.

| Category | Files | Meaning |
| --- | --- | --- |
| postgres | 898 | needs the test PostgreSQL |
| logic | 711 | tests code and checks no repository file |
| network | 205 | needs a socket to a service or the internet |
| fails-here | 29 | needs root, a tool or an install the job lacks |
| slow | 13 | passes in more than 20 s, or in more than 10 s and checks no repository file |
| browser | 5 | needs Playwright and Chromium |
| git-history | 5 | needs `origin/develop` or GitHub |

## Consistency tests that stay heavy

These files pass without PostgreSQL and check repository files as well, but miss the rule in one point; the category names it, the seconds are the time of the file in one process.
A consistency test that needs the test PostgreSQL (for example `tests/platform/hub/test_read_log_complete.py`) is counted under postgres and not named here.

- `tests/platform/contracts/test_audit_details.py` - slow, 52.3 s: the hub enforces exactly the audit detail schemas of `contracts/audit/`.
- `tests/platform/contracts/test_schemas.py` - slow, 75.0 s: every contract schema is valid Draft 2020-12, closed and resolves its references.
- `tests/platform/test_affected_tests.py` - slow, 28.7 s: the tests a merge touches, through `scripts/affected_tests.py` on temporary repositories.
- `tests/platform/test_ci_start_rule.py` - slow, 36.1 s: what the CI start rule refuses in changed workflows; that the committed ones keep it and its pins is the light `test_ci_pins.py`.
- `tests/platform/test_feature_switch_pins.py` - slow, 26.5 s: no test reads the shipped value of a feature switch.
- `tests/platform/test_release_gate.py` - slow, 106.0 s: the release gate workflow `platform-release-gate.yml`.
- `tests/platform/guest/test_contract_version.py` - git-history, 1.6 s: the contracts of a guest version need `git merge-base origin/develop HEAD`.
- `tests/platform/test_legacy_untouched.py` - git-history, 15.1 s: the platform work changes no legacy file, judged against `origin/develop`.
- `tests/platform/test_runner_decisions.py` - git-history, 5.8 s: a device decides nothing the hub can decide, judged against `origin/develop`.
- `tests/platform/test_runner_coordination_ceiling.py` - git-history, not measured: the work packages' allow-lists of coordination on the device only shrink, judged against `origin/develop` (its scan is the light `test_runner_coordination.py`).
- `tests/platform/test_subscription_kinds.py` - logic, 6.1 s: `scripts/subscription_kinds.py` on trees of its own; of the repository it reads the recipe of `make platform-lint`, the registry with its shipped copies, one credential fixture and every file of `web/src` the scan reads, and the light list has no planned second left.
- `tests/platform/test_subscription_kinds_ceiling.py` - git-history, not measured: the places that treat one subscription kind apart from the others only shrink, judged against `origin/develop` (its scan is `scripts/subscription_kinds.py`, part of `make platform-lint`).
- `tests/platform/test_runner_features_ceiling.py` - git-history, not measured: the features that make one runner device different from another only shrink, judged against `origin/develop` (its scan is the light `test_runner_features.py`).
- `tests/platform/test_install_block.py` - network, 6.5 s: the installation block of the guide runs as written and downloads its tools from the internet.
- `tests/platform/contracts/test_github_app_form.py` - fails-here, 0.2 s: the App form of the credential body `github` needs `npm ci --prefix contracts`.
- `tests/platform/contracts/test_ts_harness.py` - fails-here, 0.0 s: the TypeScript harness of the contracts needs `npm ci --prefix contracts`.
- `tests/platform/images/test_golden_template.py` - fails-here, 0.0 s: the Lima template of the golden image needs `limactl`.
