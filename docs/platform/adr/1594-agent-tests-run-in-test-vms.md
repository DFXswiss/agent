# ADR-1594: Agent tests run in test VMs; the development VM keeps one core

Status: Proposed (2026-12-18); amends [ADR-080](080-test-runs-as-operations.md) (the test run is the only place of an agent's test of a private repository), [ADR-059](059-work-vm-on-request.md) (the work VM allows everything except such tests) and the harness rules of [ADR-390](390-work-vm-size-from-the-script.md) (a script declares only more than one core).

- [KONZEPT](../KONZEPT.md): [E-08](../KONZEPT.md#e-08), [E-76](../KONZEPT.md#e-76), [E-84](../KONZEPT.md#e-84), [E-90](../KONZEPT.md#e-90)
- Deviates from DESIGN.md: no
- Summary: A test an agent starts for a private repository runs in a fresh test VM of `test.run`, never in the development VM of `workvm_exec`.
  The hub names the test programs in the device state, and the runner refuses a `workvm_exec` of such a command before any VM is used, with `params_invalid` and a sentence that names `test.run`.
  The harness rules and the tool text no longer recommend tests in the development VM or larger development VMs by example.
  Behind the switch `tests_in_run_vm` (`src/agent_hub/features.json`).

(Numbered after its pull request, `adr/README.md`.)

## Owner decision of 2026-12-18

In the words of the order: "Owner decision: separate AI/control, Ubuntu development, short-lived test and independent CI environments.
Owner expects one core sufficient for ~90% after offloading tests (hypothesis, not a quota)."
[E-90](../KONZEPT.md#e-90) records it.

## Context

- The default of a VM request without a size is already 1 core ([E-84](../KONZEPT.md#e-84) point 2): the hub names `default_cpus` in the device state (`agent_hub.vm_size.default_cpus`), and the runner's implicit start, `workvm.request` and `test.run` take it (`WorkVms._new_start`, `WorkVms.size_for`, `TestRuns._choice`).
- Production rows since 2026-12-18 00:00 UTC still show most new session and task VMs larger.
  Of 295 new rows 53 had 1 core; of the rows marked `implicit` 49 had 1 core, 56 had 2, 70 had 4 and 12 had 8.
  `implicit` marks a VM a tool call started (`workvm_exec`, `workvm_browse`), not a call without a size: such a call names its size with `cpus` or with the resource declaration of the script it runs (ADR-390), and the code gives 1 core only when it names neither.
- Where the sizes come from, as far as the repository shows them:
  - The harness rules gave sessions examples to copy: `workvm.request` with `"cpus": 4`, and the order that every script a session writes for a work VM or a test run declares what it needs, with the example `agent-resources: cpus=8`.
  - The tool text of `workvm_exec` recommended running a private repository's tests in the work VM, and a test suite's declaration (for example `cpus=8` in a `pytest.ini` or a `package.json`) then sized and enlarged the development VM.
  - The rules named "debugging a single test" as work of the development VM.
  - The pool size `POOL_CPUS` (4) only serves requests of 4 cores (`WorkVms._from_pool`); it is no default and stays.
  - The size of the session VM of a workgroup (`session_vm_cpus`, `DEFAULT_SESSION_CPUS`) is the session's own VM, not the development VM, and stays.
  - The skills of an organization are outside this repository; they can name sizes as well, and this change does not reach them.
- `test.run` (ADR-080) already gives each run a fresh VM with an export of the session workspace (uncommitted edits included, its digest the duplicate key), a time limit on the host clock, the result with state, exit code, summary and tail, and the deletion of the VM in a `finally`.
- Rule E-76 and ADR-538 section 4a as amended by ADR-820: a check of a command's content on a device applies the rule and the limits the hub sends and has none of its own.
  The runner already reads commands for the resource declarations (WV-03), the A38 local report of a public repository (WV-38) and the full suite before Review 1 (WV-39), with a tokenizer of the shell (`resources._tokens`).

## Decision

### 1. The hub names the test programs

- `agent_hub.sessions.test_rule` holds the rule:
  - the test programs: `pytest`, `py.test`, `python -m pytest`, `python -m unittest`, `tox`, `nox`, `vitest`, `jest`, `mocha` and `playwright test`;
  - the package scripts `npm test` and `npm run test` with `test:*`, the same of `yarn` and `pnpm`, `bun test` and `deno test`;
  - `go test`, `cargo test`, `cargo nextest`, `make test`, `make test-*`, `make tests` and `make check`;
  - the options of a program whose value is the next word (`make -C web test`);
  - the words that make a matched command no test run (`--version`, `--help`, `--collect-only` and the like).
- The device state names it as `test_rule` while the switch `tests_in_run_vm` is on, else null (`contracts/api/device-state.response.json`).
  Changing the list is a change of the hub alone.

### 2. The runner refuses such a command in the development VM

- `WorkVms` checks every `workvm_exec` before any VM is used or started, after the A38 checks and before the resource declaration is read (`agent_runner.workvm.test_rule`, `WorkVms._test_vm_only`).
- It reads the command as the shell splits it, with the tokenizer of the resource declarations: quotes, operators, sub-shells, redirections, comments, here-documents, `bash -c` and command and process substitutions; the prefixes the declarations drop (`VAR=value`, `sudo`, `env`, `timeout`, `npx`, `uv run` and others) are dropped.
  Backtick substitutions and `$(...)` inside double quotes, which the tokenizer keeps as text, are found by `test_rule.hidden`, outside single quotes, escapes, comments and here-documents.
  No text is searched, so a quoted argument of another command (`grep -rn "pytest" docs`) is no command.
- A command the rule names is the tool error `params_invalid` with a sentence that names `test.run`, the cwd and `workvm_sync` `from_vm` for files changed only in the work VM.
  Nothing runs in its place: no silent run in the development VM, no run on another tree.
- A command of a public repository stays allowed: `test.run` refuses that repository (`repo_not_allowed`, ADR-552), and a targeted test of it may still be debugged in the work VM.
  The runner decides that with the same rule as the pre-check of `test.run` (`public_ci.decide`), so a test is refused in the work VM exactly where `test.run` takes it.
- Without the hub's rule (null while the switch is off, or absent from a hub older than the rule) nothing is checked: the runner never makes up a rule.
- A rule in another form is a visible failure, never a silent default (ADR-820 §4 and §5): the call is the tool error `unavailable` with `decision_missing test_rule`, nothing runs, and the runner logs `runner.workvm decision_missing field=test_rule`.
- The exemption of a public repository is the existing decision WV-38 of the device (`runner-logic-inventory.md`, verdict `moves`, package WP-19), recorded there with this second use; it moves to the hub or the guest with WV-38 and adds no rule of the device's own.
- `workvm_exec` with `target` `mac` (the dedicated Mac), `test.run` itself and the CI checks are not touched.

### 3. The test VM keeps what the run needs

- `test.run` is unchanged: its cores (the request's `cpus`, the declaration of the command's script, else 1 core), its time limit, its result and the deletion of its VM.
- The workspace under test is the session workspace as `test.run` exports it, uncommitted edits included; an export that fails ends the operation `upstream_error`, and no run starts.

### 4. The development VM keeps one core unless a caller names more

- The default stays as it is: a new development VM without `cpus` and without a declaration gets the hub's `default_cpus`, 1 core.
- The harness rules and the tool text of `workvm_exec` no longer name larger sizes by example: the example of `workvm.request` names no `cpus`, and a script declares cores only when it needs more than one.
  The example of `test.run` keeps `"cpus": 4`: a test run's size is deliberate and ends with the run.
- Explicit sizes stay: the `cpus` of a call, a declaration a script makes, the session VM size of a workgroup, the pool and the CI definitions (`.agent/ci.json`).
- No running VM is resized.

## Limits

- What the rule does not name is no test for the platform:
  - a script file that runs tests (`./run_tests.sh`) and a `make` target of another name;
  - a test runner inside a container (`docker compose run app pytest`) and inline code (`python -c "import pytest; pytest.main()"`);
  - an option with a value the rule does not know before the subcommand (`npm --loglevel warn test`);
  - a command built at run time (`eval "$CMD"`);
  - a substitution in the text of a here-document with an unquoted delimiter, which the shell runs but the reader skips with every here-document text;
  - a backtick substitution nested in another one with escaped backticks (`` echo `echo \`pytest\`` ``), whose inner part the reader keeps as text.
- Such a command still runs in the development VM; the harness rules tell the session to run every test with `test.run`.
  The platform does not restrict the shell beyond the rule, by decision: an arbitrary shell command cannot be classified reliably, and the development VM keeps building, formatting and lint.
- A refusal can also hit a command that only resembles a test run and is not exempt (`pytest --fixtures`); the sentence names `test.run`, which runs it as well.
- `test.run` tests the session workspace, not the files of the development VM; a session that changed files only inside the work VM brings them back with `workvm_sync` first, as the sentence says.
  The runner does not compare the two trees.
- An older runner ignores `test_rule` and checks nothing; the release raises no runner version, because the hub needs nothing from the runner to work (contracts/changes/ADR-1594.md).
- The production figures above are what the owner read; the share of copied examples, declarations, organization skills and deliberate sizes in them is not measured, and the effect of this change is to be read in the same rows after the release.

## Consequences

- A session gets the sentence instead of a test run in its development VM and requests `test.run`, which costs a fresh VM and the install of the test's dependencies per run.
- The development VM is neither started nor enlarged for a refused test.
- The switch `tests_in_run_vm` turns the refusal on or off per environment with one line.

## Tests

- `tests/platform/runner/workvm/test_test_rule.py`: the rule from the device state, every program of the hub's rule, prefixes, `bash -c`, substitutions (also backticks and inside double quotes), quoted arguments (no false positive for single-quoted or escaped text), exempt words, valued options, the refusal of `workvm_exec` before any VM, the public repository, the call without a rule.
- `tests/platform/hub/sessions/test_test_rule.py`: the rule while the switch is on, null while it is off, and the rule validates against the contract of the device state.
- `tests/platform/images/test_harness_rules.py`: the new statements of the rules and the removed examples.

## Amendment of 2026-12-19 (ADR-1836)

While the switch `work_vm_one_core` is on, the development VM keeps exactly one core by the hub's cap, not only by its default: a larger size is refused, and the test VM of `test.run` keeps the sizes of the class table ([ADR-1836](1836-ordinary-work-vms-have-one-core-test-vms-count-apart.md)).

## Amendment of 2026-12-22 (ADR-2054)

While the switch `work_vm_one_core_all` is on, the test VM of `test.run` has exactly one core as well, by the owner's decision of 2026-12-22 ([KONZEPT E-97](../KONZEPT.md#e-97), [ADR-2054](2054-every-work-vm-has-one-core-test-run-included.md)).
A larger `cpus` or declaration of a test run is refused with `vm_size_invalid` before its VM starts.
The example of `test.run` in the harness rules names no `cpus` any more, so a copied example is valid whatever the switch says (section 4 above).

## Amendment of 2026-12-23 (ADR-552)

The exception for public repositories in section 2 is withdrawn by the owner's decision of 2026-12-23 ([ADR-552](552-tests-of-public-repositories-run-on-github-actions.md), addendum): `test.run` takes a public repository, so its tests are refused in the development VM like those of a private one.
Lint and formatting checks belong to `test.run` as well; the harness rules and the tool text say so, and the refusal covers the test programs of the hub's rule only.
The hub's rule names `agent a38 run` and `agent a38 job` from then on, also as `python -m agent_cli.a38` and `python -m agent_cli a38`; a call of the script file (`python src/agent_cli/a38.py run`) stays outside the rule like every other script file.
