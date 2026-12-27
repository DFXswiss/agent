# Runbook: Claude Code upgrade gate

Scope: changing the pinned Claude Code version of the golden image
([05 §15](../spec/05-runner.md#15-claude-code-updates), [07 §2.1](../spec/07-testing.md#21-e2e-tests), [07 §2.2](../spec/07-testing.md#22-performance-tests-perf), [07 §2.4](../spec/07-testing.md#24-live-tests-live), ADR-008, ADR-021, ADR-025).
The same gate applies to every change of the golden image, the managed settings, the harness, the sandbox code or the
model gateway ([07 §8](../spec/07-testing.md#8-ci-definitions), last rule).
Claude Code updates are never taken
automatically: the auto-updater is off in the golden (`DISABLE_AUTOUPDATER`, managed settings).

## 1. Prepare the pin (agent repository, own branch)

1. In `images/versions.json` set `claude_code`, both tarball URLs (npm wrapper and native `linux-arm64` package)
   and their `sha256`, computed from the downloaded tarballs (never copied from a third party).
2. Read the release notes of every version between the old and the new pin for: hook events and their payloads,
   managed-settings keys, permission rules, environment variables, TUI start and input box, MCP behaviour, new
   network endpoints.
   Note each finding in the change's decision file.
3. Run `make platform-ci` (unit tests of `agent_guest.sandbox.settings`, policy and hook handling).
4. Re-check the subscription login against the new version (ADR-051): the runner reads the screen of
   `claude setup-token`, and its labels ("Browser didn't open?
   Use the URL below to sign in", "Paste code here if
   prompted", "OAuth error", "OAuth token") and drawing are pinned to the version in `CHECKED_VERSION` of
   `src/agent_runner/login/setup_token.py`; a test fails until that constant equals the new pin.
   Run the login session
   against the new program on a runner-like host with a deliberately wrong code and no account (the KOR-21 probe:
   the code page link drawn under that label is relayed, and it differs from the localhost redirect handed to `BROWSER`,
   input field recognised, `code_invalid` within seconds, the program still running), record a fresh raw PTY recording
   if the drawing changed, adapt the labels, the screen and the login-CLI double in the same change, then set
   `CHECKED_VERSION`.
   Never sign in with a real account for this.
   The full login of further subscriptions (ADR-092, `src/agent_runner/login/full_login.py`) is checked the same way
   up to the code input: `claude auth login --claudeai --email <address>` with the login's private `PATH` - the link
   of the code page still under "If the browser didn't open, visit:", the input field, every keychain access through
   `security` in `PATH` (the private script answers lookups and deletes with 44, refuses everything else with 1
   and writes nothing; the keychain is never written), the plaintext store `.credentials.json` with
   `claudeAiOauth` named in the program, and the renewal request (token endpoint, client ID, JSON
   `grant_type: refresh_token`) unchanged; else adapt `SUBSCRIPTION_LOGIN_ARGV`, `CLAUDE_TOKEN_URL`,
   `CLAUDE_OAUTH_CLIENT_ID`, the labels and the double.
   Also check the program's reaction to the private `security` past the code input against the measurement with
   2.1.330 on 2026-11-30: a failed lookup stops it ("Couldn't save your login …", exit 1); not found (44) for
   lookup and delete plus a refused write keeps the plaintext store and exits 0.

## 2. Gate (all on the runner device, all must pass)

- Step: Golden build with the new version
  - Command: `agent-runner image build --claude-version <V>` in a test home ([golden-image-release.md](golden-image-release.md))
  - Pass: build green: smoke tests, sandbox self-test, Landlock ABI ≥ 4, TUI start recorded
- Step: Linux guest suite on that golden
  - Command: `make platform-ci-linux` (agent)
  - Pass: green, coverage data combined
- Step: Model-double E2E
  - Command: `e2e/platform/run.sh --topology t1` (full suite, desktop)
  - Pass: green; the model double fails on any unknown route or header, so a new upstream call of Claude Code shows here
- Step: PERF-01 time to working
  - Command: `e2e/platform/run.sh --topology t1 --only PERF-01` with `E2E_PERF_RUNS=20 E2E_PERF_SHORT_RUNS=10`
  - Pass: every run and p95 < 10 s (07 §5.3); compare with the previous version's numbers
- Step: Eval set of the session harness (`evals/harness/README.md`, [ADR-2946](../adr/2946-an-eval-set-measures-the-session-harness.md)); it runs in test VMs, not on the runner device
  - Command: the run of the README on the change's head with the new version, compared with the baseline of `develop`
  - Pass: the difference is not **worse**; the report is named in the acceptance file; when no report can be made or compared yet, the exception of `CONTRIBUTING.md`, section "Changes of the session harness", holds here as well
- Step: Live mini turn (optional, owner decision)
  - Command: LIVE-03 with a subscription access token, read-only (07 §2.4)
  - Pass: answer received

The attack suite (`scripts/run-atk.sh`) is no step of this gate ([ADR-008](../adr/008-session-isolation-in-shared-vm.md#amendment-of-2026-12-22), owner decision of 2026-12-22); for a change this gate covers it runs only when a person orders it.
A further agent program still needs its own acceptance run, for the program and for every upgrade of it ([ADR-021](../adr/021-single-agent-software-v1.md), [PROGRAMS.md](../atk/PROGRAMS.md), `images/atk-gate.json`); a change that keeps that program's pin needs none.

Record the results (versions, run IDs, pass counts, PERF numbers) in the change's acceptance file under
`docs/platform/acceptance/`.

### 2a. A new model generation

A new model generation changes no pin, but it changes what the harness is needed for.
Before it becomes a default of the platform, do these steps; the exception of `CONTRIBUTING.md`, section "Changes of the session harness", for a report that cannot be made or compared yet holds for them as well:

1. Run the eval set with the present default model and with the new one, on the same commit of `develop` and with 3 runs per case each, and compare the two reports with `compare <new model's report> --two-models --baseline <present model's report>`.
   The judge is a third model in both runs.
2. Validate the judge again when the judge model changes too; it is never the model under test.
3. Read the transcripts of the cases whose result changed, and name in the acceptance file each rule the new model keeps without being told; taking such a rule out is a pull request of its own with its own report.
4. Read the core (`images/harness/RULES.md`) and every topic (`images/harness/topics/`) again and ask of each sentence what the new model does right without it ([ADR-3248](../adr/3248-session-rule-entries-say-what-no-mechanism-says.md)).
   Name the sentences to delete in the acceptance file; they go with the pull request of step 3, each with a row in [session-rules-mapping.md](../session-rules-mapping.md).
   Rules on secrets, production, destructive or outward-facing actions and a person's confirmation stay.
   When the new model needs a sentence more, it goes into a topic or an entry; the core stays inside its budget of 200 lines, 24 000 bytes and 120 characters a line.
5. Store the report of the new default model as the baseline once it is the default.

## 3. Release

Merge the pin change, then release it with the platform release command
([platform-release.md](platform-release.md)): the pin is part of the golden's bundle, so every platform device builds
the new golden and installs the same Claude Code version on its host (`release.host … claude=installed_<V>`;
[runner-installation.md §1](runner-installation.md#1-prerequisites): the subscription login runs it there, doctor
`login_cli`; legacy path of rule [E-62](../KONZEPT.md#e-62) until the strip of
[ADR-538](../adr/538-a-runner-is-only-hardware.md), a stripped device has no Claude Code on the host); the runner
switches as well, because the pin change moves `login/setup_token.py` `CHECKED_VERSION`
with it (a test keeps the two equal).
Release on one runner
device first - the release command with a device list that names only that device (its setting `RELEASE_RUNNERS`) -
and on the others after a day without incidents.
Running workgroup VMs move to the new golden at their next start
(05 §3.5).
Rollback = release the commit with the previous pin; it builds that golden and installs that version
again.
A device installed without the release command follows [golden-image-release.md](golden-image-release.md).

## 4. When the gate fails

- A hook or settings change in Claude Code: adapt `agent_guest` (policy, hook handling, managed settings) in its
  own change with tests, then run the whole gate again.
  Never relax the OS layer to make a step pass.
- A new upstream route: add it to the model double only if the route is legitimate (documented by Anthropic), with
  a test; otherwise the version is refused.
- PERF-01 regression: measure the TUI start in the build record; a slower start above the budget blocks the version.
- Stay on the old pin until all of this is green; there is no partial rollout.
