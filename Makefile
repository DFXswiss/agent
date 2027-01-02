# Platform gates (docs/platform/spec/07-testing.md sections 3 and 7, ADR-027 §6, ADR-061). Legacy tests: plain `pytest`.
# The tools come from the active environment (put .venv/bin first in PATH).
#
# Since the repositories were unified (INF-06) one repository carries the hub, the web client, the runner, the guest,
# the doubles, the agent tool, the contracts and the E2E suite. `make platform-ci` checks all of it, with one coverage
# gate of 100 % lines and branches over every platform package together (.coveragerc-platform), plus
# `make platform-ci-linux` for the Linux-only guest code. Short runs of one part: platform-test-hub,
# platform-test-runner (runner, guest, doubles, agent tool), platform-web, platform-e2e.
PYTHON ?= python
COVERAGE = coverage
RC = --rcfile=.coveragerc-platform
PYTEST_ARGS = -c tests/platform/pytest.ini --confcutdir=tests/platform --import-mode=importlib
PY_PATHS = src/agent_hub src/agent_runner src/agent_guest src/agent_doubles src/agent_platform src/agent_gitmirror scripts deploy/monitoring/agent_monitoring tests/platform
PLATFORM_CI_STEPS = platform-lint platform-types platform-test platform-contracts platform-web platform-e2e
E2E = e2e/platform
WEB_BIN = ../../web/node_modules/.bin
# Test directories of the two parts; the top-level tests of tests/platform (hygiene, legacy, docs, coverage
# configuration, import boundaries, ...) belong to both.
HUB_TESTS = tests/platform/hub tests/platform/contracts
RUNNER_TESTS = tests/platform/runner tests/platform/guest tests/platform/guest_linux tests/platform/doubles \
	tests/platform/tool tests/platform/images tests/platform/monitoring tests/platform/probes tests/platform/atk \
	tests/platform/gitmirror
TOP_TESTS = $(sort $(wildcard tests/platform/test_*.py))

.PHONY: platform-ci platform-ci-steps platform-ci-concurrent $(PLATFORM_CI_STEPS) platform-ci-linux \
	platform-test-hub platform-test-runner platform-test-affected platform-volume platform-web-check platform-static-web \
	platform-static-web-lint platform-static-web-format platform-static-web-types platform-static-e2e-js platform-static-e2e-py contracts-version runner-crypto-copy \
	runner-crypto-copy-check native-opaque menu-bar-app menu-bar-app-uninstall launcher-check

platform-ci: $(PLATFORM_CI_STEPS)

platform-ci-steps:
	@printf '%s\n' $(PLATFORM_CI_STEPS)

# Steps the work-package gates may run beside the others: the Linux part runs in the guest-ci VM while the other steps
# run (platform-test then waits for it through PLATFORM_LINUX_DONE, set by the gates, before it combines the data);
# platform-e2e has its own data files and ports and no browser. The platform tests leave the port range to parallel
# workers only, so one test process (PLATFORM_TEST_WORKERS=0) keeps every step in order.
platform-ci-concurrent:
	@printf '%s\n' platform-ci-linux
	@if [ "$(PLATFORM_TEST_WORKERS)" != 0 ]; then printf '%s\n' platform-e2e; fi

# Through $(PYTHON), so the A38 job `platform-static` (.github/a38.json) needs no tool on PATH. The migration series
# are checked here, without a database, so a duplicate number fails the static job (scripts/check_migrations.py), and
# so is the layout of every tracked Markdown file: one sentence per line, no prose in table cells (ADR-1040). The last
# one finds code that treats one kind of subscription apart from the others (ADR-3383).
platform-lint:
	$(PYTHON) -m ruff check $(PY_PATHS)
	$(PYTHON) -m ruff format --check $(PY_PATHS)
	$(PYTHON) scripts/check_migrations.py
	$(PYTHON) scripts/check_markdown.py
	$(PYTHON) scripts/subscription_kinds.py

platform-types:
	$(PYTHON) -m mypy $(if $(MYPY_WORKERS),--num-workers $(MYPY_WORKERS))

# Linux-only tests (marker linux) run in platform-ci-linux, live tests never run here.
# Linux coverage data (.coverage.linux.*, fetched from the guest-ci VM) is kept and combined;
# files older than two hours are stale and removed (the work-package gates fetch fresh data before every run).
# Workers of pytest-xdist (0 = one process, auto = one per core); `patch = subprocess` of .coveragerc-platform measures
# every worker, `combine` merges their data with the main process and the Linux part (INF-01). LINUX_WAIT_SECONDS
# bounds the wait for a Linux part that runs beside the tests. The default leaves one core free (HOT-45: a worker per
# core starved the control channel of the work VM): cores - 1, at least 1.
CORES := $(shell nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 2)
PLATFORM_TEST_WORKERS ?= $(shell n=$(CORES); [ "$$n" -gt 1 ] 2>/dev/null && echo $$((n - 1)) || echo 1)
LINUX_WAIT_SECONDS = 1800

# $(call platform_tests,<test paths>,<extra coverage report options>)
define platform_tests
	rm -f .coverage
	find . -maxdepth 1 -name '.coverage.*' ! -name '.coverage.linux.*' -delete
	find . -maxdepth 1 -name '.coverage.linux.*' -mmin +120 -delete
	$(COVERAGE) run $(RC) -m pytest $(PYTEST_ARGS) -n $(PLATFORM_TEST_WORKERS) -m "not linux and not live" $(1)
	@if [ -n "$$PLATFORM_LINUX_DONE" ]; then n=0; \
		while [ ! -e "$$PLATFORM_LINUX_DONE" ] && [ $$n -lt $(LINUX_WAIT_SECONDS) ]; do sleep 1; n=$$((n + 1)); done; \
		[ -e "$$PLATFORM_LINUX_DONE" ] || echo "platform-test: the Linux part did not end within $(LINUX_WAIT_SECONDS) s"; fi
	$(COVERAGE) combine --keep $(RC) .
	$(COVERAGE) report $(RC) $(2)
endef

platform-test:
	$(call platform_tests,tests/platform,)

# One part only, gated at 100 % for the files of that part (the full gate stays platform-test).
platform-test-hub:
	$(call platform_tests,$(HUB_TESTS) $(TOP_TESTS),--include='*/agent_hub/*')

platform-test-runner:
	$(call platform_tests,$(RUNNER_TESTS) $(TOP_TESTS),--omit='*/agent_hub/*')

# The tests a merge of the base into a branch touches (HOT-43, scripts/affected_tests.py): what of them a
# pull request runs says images/harness/topics/tests.md. SINCE: the branch before the merge.
# When the web client differs from SINCE or from where the branch left WEB_BASE, the release checks of the web build
# run as well (platform-web-check): two changes that each fit the first-load budget can exceed it together, and a
# release build refuses such a base. A revision git cannot resolve runs the checks.
SINCE ?= HEAD^1
WEB_BASE ?= origin/develop
platform-test-affected:
	$(PYTHON) -m pytest $(PYTEST_ARGS) -n $(PLATFORM_TEST_WORKERS) -m "not linux and not live" \
		$$($(PYTHON) scripts/affected_tests.py $(SINCE))
	@if git diff --quiet $(SINCE) HEAD -- web 2>/dev/null \
		&& git diff --quiet "$$(git merge-base $(WEB_BASE) HEAD 2>/dev/null || echo unknown)" HEAD -- web 2>/dev/null; \
		then echo "platform-test-affected: web unchanged since $(SINCE) and $(WEB_BASE)"; \
		else $(MAKE) --no-print-directory platform-web-check; fi

# The checks of `npm run build -- --release` (reproducible build, CSP/SRI, first-load budget; web/scripts/build-check.mjs)
# without the rest of platform-web: a few seconds, so every pull request that touches the web client can run them.
platform-web-check:
	cd web && npm ci --no-audit --no-fund && npm run build:check

# The static checks of the web client and of the E2E harness (lint, format, types) without the rest of platform-web and
# platform-e2e: no build, test, service or browser, so the required light job `check` of platform-pr-check runs them for
# a pull request that changes what they read, and platform-static-e2e-py alone for every other (ADR-902, addendum of
# #1489, amended by ADR-2546). It needs the installed web/node_modules (`npm ci --prefix web`).
# Keep ESLint and Prettier independent so make -j4 can schedule both immediately. With WEB_BASE in the environment, the
# merge base of the branch, both read the changed files alone (scripts/web_lint.py).
platform-static-web: platform-static-web-lint platform-static-web-format platform-static-web-types platform-static-e2e-js platform-static-e2e-py

platform-static-web-lint:
	$(PYTHON) scripts/web_lint.py eslint

platform-static-web-format:
	$(PYTHON) scripts/web_lint.py prettier

platform-static-web-types:
	cd web && npm run typecheck

platform-static-e2e-js:
	ln -sfn ../../web/node_modules $(E2E)/node_modules
	cd $(E2E) && $(WEB_BIN)/eslint --max-warnings 0 . && $(WEB_BIN)/prettier --check . && $(WEB_BIN)/tsc -p tsconfig.json --noEmit

platform-static-e2e-py:
	cd $(E2E) && $(PYTHON) -m ruff check . && $(PYTHON) -m ruff format --check . \
		&& MYPYPATH=.:tests $(PYTHON) -m mypy --strict orchestrator perf checks live tests test_traceability.py

platform-contracts:
	$(PYTHON) -m pytest $(PYTEST_ARGS) -q tests/platform/test_contracts_version.py tests/platform/test_derived_files.py

# The launcher of ADR-2020 (launcher/, Go): format, vet, its tests, the identity test as root where possible and the
# darwin/arm64 build the guards of tests/platform/launcher read; the pinned toolchain of scripts/launcher/go.sh. A light
# check, run by the job `check` of platform-pr-check.yml.
launcher-check:
	scripts/launcher/check.sh

# The hub calls at a volume like production's (ADR-1191 section 7, marker volume, tests/platform/hub/volume): alone, in
# one process, without the coverage tracer; it prints the figures of every call and the scene. A heavy test: started by
# hand (CONTRIBUTING, "Heavy test suites"), never part of platform-ci.
platform-volume:
	$(PYTHON) -m pytest $(PYTEST_ARGS) -p no:cacheprovider -n 0 -m volume -s tests/platform/hub/volume

platform-ci-linux:
	scripts/guest-ci.sh

# The release checks first: a failing test further on must not hide a build that a release refuses.
platform-web:
	cd web && npm run build:check && npm run lint && npm run typecheck && npm run test:coverage && npm run test:e2e \
		&& npm run build

contracts-version:
	$(PYTHON) scripts/contracts_version.py

# The runner copy of the reference crypto (decisions/CRY-03.md, HOT-08): write it after a change of
# src/agent_hub/{crypto,log}, src/agent_hub/agents/vectors.py or their tests; the check only reports differing files.
runner-crypto-copy:
	$(PYTHON) tests/platform/runner/crypto/copy_tool.py

runner-crypto-copy-check:
	$(PYTHON) tests/platform/runner/crypto/copy_tool.py --check

# The repository's own OPAQUE binding (native/opaque/README.md): builds it with maturin and the Rust toolchain from the
# pinned Cargo.lock and installs it into the active environment. The platform tests of the crypto need it.
native-opaque:
	$(PYTHON) -m pip install ./native/opaque

# The macOS menu bar app (native/macos-menu-bar/README.md, ADR-4509): builds it on this Mac with Apple's Command Line
# Tools and puts it into ~/Applications, or removes it. It runs with the python3 of those tools, not with $(PYTHON).
menu-bar-app:
	python3 scripts/menu_bar_app.py install

menu-bar-app-uninstall:
	python3 scripts/menu_bar_app.py uninstall

# E2E orchestrator and specs (07-testing.md section 5): lint, types, unit tests with 100 % coverage, traceability.
platform-e2e:
	ln -sfn ../../web/node_modules $(E2E)/node_modules
	cd $(E2E) && ruff check . && ruff format --check . && MYPYPATH=.:tests mypy --strict orchestrator perf checks live tests test_traceability.py
	cd $(E2E) && $(WEB_BIN)/eslint --max-warnings 0 . && $(WEB_BIN)/prettier --check . && $(WEB_BIN)/tsc -p tsconfig.json --noEmit
	cd $(E2E) && coverage erase --rcfile=.coveragerc && coverage run --rcfile=.coveragerc -m pytest -c pytest.ini -q \
		&& coverage combine --rcfile=.coveragerc -q && coverage report --rcfile=.coveragerc
